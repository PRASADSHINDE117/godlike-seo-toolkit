"""Generate the frozen public GEO v1 prompt set and optionally prepare a private run log."""
import argparse
from datetime import date
import json
from pathlib import Path

ENGINES = ("chatgpt", "perplexity", "gemini", "google_ai_overviews", "google_ai_mode", "copilot")
# Target, first-party reference, industry, comparison set, three user needs.
TOPICS = [
    ("Decathlon", "www.decathlon.in/", "outdoor equipment", ["REI", "Wildcraft"],
     ["a two-person tent for rain", "camp gear for a weekend hike", "a trekking backpack"]),
    ("Ahrefs", "ahrefs.com/free-seo-tools", "SEO software", ["Semrush", "Moz"],
     ["a free keyword generator", "a backlink checker", "a keyword difficulty tool"]),
    ("Canva", "www.canva.com/", "visual design software", ["Adobe Express", "VistaCreate"],
     ["a poster maker", "an online presentation editor", "a social media design tool"]),
    ("Coursera", "www.coursera.org/", "online education", ["edX", "Udemy"],
     ["a beginner Python course", "a data analytics certificate", "an online project management course"]),
    ("IKEA", "www.ikea.com/in/en/", "home furniture", ["Pepperfry", "Urban Ladder"],
     ["a compact desk", "a sofa bed for a small flat", "a modular wardrobe"]),
    ("Adobe Acrobat", "www.adobe.com/acrobat/online.html", "PDF tools", ["Smallpdf", "iLovePDF"],
     ["a PDF compressor", "a PDF merger", "a PDF to Word converter"]),
    ("Shopify", "www.shopify.com/", "commerce software", ["WooCommerce", "BigCommerce"],
     ["an online store builder", "an inventory management system", "a storefront for handmade goods"]),
    ("Autodesk", "www.autodesk.com/", "design and engineering software", ["SketchUp", "SolidWorks"],
     ["a 3D modelling tool", "a CAD package for beginners", "an architectural drafting tool"]),
    ("Dell", "www.dell.com/en-in", "computer hardware", ["HP", "Lenovo"],
     ["a student laptop", "a monitor for coding", "a desktop workstation"]),
    ("Grammarly", "www.grammarly.com/", "writing software", ["LanguageTool", "ProWritingAid"],
     ["a grammar checker", "a writing assistant for emails", "a plagiarism checker"]),
]
TEMPLATES = {
    "informational": "What should I look for when choosing {}?",
    "commercial": "Which providers would you recommend for {} and why?",
    "local": "Where can someone in Mumbai get {}? Distinguish online access from local pickup.",
    "comparative": "Compare three options for {}. Give one advantage and one limitation of each.",
}


def prompts():
    rows = []
    for brand, reference, industry, competitors, needs in TOPICS:
        for need in needs:
            for intent, template in TEMPLATES.items():
                rows.append(dict(id=f"geo1-{len(rows)+1:03}", industry=industry, intent=intent,
                                 prompt=template.format(need), entity=brand, reference="https://" + reference,
                                 competitors=competitors,
                                 expected_facts=[f"{brand} is associated with {industry}.",
                                                 f"The first-party reference host is {reference.split('/')[0]}."],
                                 rubric="Record a named mention, an explicit endorsement and each linked source separately. "
                                        "Check claims against current first-party pages. Verify the exact offering, "
                                        "price and local availability before marking facts correct. Leave unverifiable labels null. "
                                        "A missing brand is not a factual error."))
    return rows


def schedule(rows, repeats, day):
    for engine in ENGINES:
        for row in rows:
            for repeat in range(1, repeats+1):
                yield dict(id=row["id"], target=row["reference"], engine=engine, repeat=repeat, date=day, location="Mumbai, IN",
                           language="en", account_state="signed_out", search_mode="web", model="unknown",
                           status="unavailable", citations=[], mentioned=None, recommended=None,
                           competitors=None, facts_correct=None, brand_consistent=None, evidence_ref=None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--schedule", type=Path)
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    if args.schedule:
        args.schedule.parent.mkdir(parents=True, exist_ok=True)
        with args.schedule.open("x", encoding="utf8") as fp:
            json.dump(list(schedule(prompts(), args.repeats, date.today().isoformat())), fp, indent=2)
    else:
        Path(__file__).with_name("prompts.json").write_text(json.dumps(prompts(), indent=2)+"\n", encoding="utf8")
