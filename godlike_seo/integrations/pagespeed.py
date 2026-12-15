"""
Google PageSpeed Insights & Core Web Vitals (CrUX) Production API Integration.

Directly queries Google's PageSpeed Insights API (mobile-first indexing) for:
- Overall Lighthouse Performance Score (0-100)
- Official Core Web Vitals (LCP, CLS, INP, FCP, TTFB) with PASS / FAIL assessments
- Diagnostic Optimization Opportunities (render-blocking assets, image compression, unused JS)
- Explicit inconclusive results when measurements are unavailable
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

PAGESPEED_API_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


@dataclass
class MetricThreshold:
    value: Optional[float]
    unit: str
    status: str       # GOOD, NEEDS_IMPROVEMENT, POOR
    threshold_good: float
    threshold_poor: float


@dataclass
class CoreWebVitalsAssessment:
    url: str
    strategy: str                         # "mobile" or "desktop"
    performance_score: Optional[float]             # 0 to 100
    overall_status: str                  # "PASS", "NEEDS_IMPROVEMENT", "FAIL"
    lcp: MetricThreshold
    cls: MetricThreshold
    inp: MetricThreshold
    fcp: MetricThreshold
    ttfb: MetricThreshold
    opportunities: List[Dict[str, Any]] = field(default_factory=list)
    is_live_crux: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "url": self.url, "strategy": self.strategy,
            "performance_score": self.performance_score, "overall_status": self.overall_status,
            **{name: {"value": metric.value, "unit": metric.unit, "status": metric.status}
               for name in ("lcp", "cls", "inp", "fcp", "ttfb") for metric in [getattr(self, name)]},
            "opportunities_count": len(self.opportunities), "is_live_crux": self.is_live_crux,
        }


class PageSpeedInsightsClient:
    """Queries Google PageSpeed Insights API for real-user and lab performance diagnostics."""

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.environ.get("PAGESPEED_API_KEY")

    def run_audit(
        self,
        url: str,
        strategy: str = "mobile",
        categories: Optional[List[str]] = None,
    ) -> CoreWebVitalsAssessment:
        """Return a partial report if measurements are unavailable."""
        params: Dict[str, Any] = {
            "url": url,
            "strategy": strategy,
            "category": categories or ["performance"],
        }
        if self.api_key:
            params["key"] = self.api_key

        try:
            resp = requests.get(PAGESPEED_API_URL, params=params, timeout=20)
            if resp.status_code == 200:
                data = resp.json()
                return self._parse_api_response(url, strategy, data)
            else:
                logger.warning("PageSpeed Insights API returned status %d", resp.status_code)
        except Exception as e:
            logger.debug("PageSpeed Insights network query failed (%s); measurements unavailable.", type(e).__name__)

        return self._parse_api_response(url, strategy, {})

    def _parse_api_response(self, url: str, strategy: str, data: Dict[str, Any]) -> CoreWebVitalsAssessment:
        lighthouse = data.get("lighthouseResult", {})
        categories = lighthouse.get("categories", {})
        perf = categories.get("performance", {})
        score = round(float(perf["score"]) * 100, 1) if perf.get("score") is not None else None
        audits = lighthouse.get("audits", {})
        field_metrics = data.get("loadingExperience", {}).get("metrics", {})

        def measured(value, unit, good, poor, divisor=1):
            if value is None:
                return MetricThreshold(None, unit, "INCONCLUSIVE", good, poor)
            value = float(value) / divisor
            status = "GOOD" if value <= good else ("NEEDS_IMPROVEMENT" if value <= poor else "POOR")
            return MetricThreshold(value, unit, status, good, poor)

        def lab(key):
            return audits.get(key, {}).get("numericValue")

        def field(key):
            return field_metrics.get(key, {}).get("percentile")

        lcp_metric = measured(field("LARGEST_CONTENTFUL_PAINT_MS"), "s", 2.5, 4, 1000)
        cls_metric = measured(field("CUMULATIVE_LAYOUT_SHIFT_SCORE"), "", .1, .25, 100)
        inp_metric = measured(field("INTERACTION_TO_NEXT_PAINT"), "ms", 200, 500)
        fcp_metric = measured(lab("first-contentful-paint"), "s", 1.8, 3, 1000)
        ttfb_metric = measured(lab("server-response-time"), "ms", 800, 1800)
        statuses = {m.status for m in (lcp_metric, cls_metric, inp_metric)}
        overall_status = ("INCONCLUSIVE" if "INCONCLUSIVE" in statuses else
                          "PASS" if statuses == {"GOOD"} else "FAIL")

        opportunities: List[Dict[str, Any]] = []
        for audit_id, audit_info in audits.items():
            if audit_info.get("details", {}).get("type") == "opportunity" and audit_info.get("numericValue", 0) > 100:
                opportunities.append({
                    "id": audit_id,
                    "title": audit_info.get("title", ""),
                    "description": audit_info.get("description", ""),
                    "estimated_savings_ms": round(float(audit_info.get("numericValue", 0)), 1),
                })

        return CoreWebVitalsAssessment(
            url=url,
            strategy=strategy,
            performance_score=score,
            overall_status=overall_status,
            lcp=lcp_metric,
            cls=cls_metric,
            inp=inp_metric,
            fcp=fcp_metric,
            ttfb=ttfb_metric,
            opportunities=opportunities[:5],
            is_live_crux=overall_status != "INCONCLUSIVE",
        )
