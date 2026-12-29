"""Reports are generated from immutable server-side scan results, not client scores."""
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer


def percent(value):
    return "Not assessed" if value is None else f"{value}%"


def make_pdf_report(result):
    output = io.BytesIO()
    doc = SimpleDocTemplate(output, title="VeriTextAI Similarity Report", author="VeriTextAI",
                            rightMargin=.55 * inch, leftMargin=.55 * inch, topMargin=.6 * inch, bottomMargin=.6 * inch)
    styles = getSampleStyleSheet()
    styles["Heading1"].textColor = colors.HexColor("#312e81")
    story = []
    def add(text, style="BodyText"):
        story.append(Paragraph(escape(str(text)), styles[style]))
        story.append(Spacer(1, 5))
    add("VeriTextAI Similarity Report", "Title")
    add(result["filename"], "Heading1")
    add(f"Scan {result['scan_id']} · {result['timestamp']}")
    add(f"Detected text share: {percent(result['overall_score'])} | Engine: {result['engine']} | Status: {result['analysis_status']}")
    add(f"Compared reference chunks: {result['reference_sentences']}. {result['web_coverage']['note']}")
    add(result["disclaimer"])
    add("Sentence breakdown", "Heading1")
    for item in result["sentence_results"]:
        add(f"{item['index'] + 1}. {item['match_kind'].replace('_', ' ').title()} — {percent(item['similarity'])}", "Heading3")
        add(item["text"])
        if item.get("citation_hint"):
            add("Possible citation. Review attribution manually.")
        if item["matched_sentence"]:
            add(f"Matched source: {item['matched_source']} ({item['source_coverage']})")
            add(item["matched_sentence"])
            if item["matched_url"]:
                add(item["matched_url"])
    doc.build(story)
    output.seek(0)
    return output
