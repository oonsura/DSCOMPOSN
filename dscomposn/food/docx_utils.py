"""Shared python-docx helper functions for Thai documents and tables."""
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

THAI_FONT = 'TH Sarabun New'


def set_cell_bg(cell, hex_color):
    """Set solid background fill color on a python-docx table cell."""
    tc = cell._tc
    tcPr = tc.get_or_add_tcPr()
    shd = OxmlElement('w:shd')
    shd.set(qn('w:fill'), hex_color)
    shd.set(qn('w:color'), 'auto')
    shd.set(qn('w:val'), 'clear')
    tcPr.append(shd)


def set_thai_run_font(run, size_pt, bold=False, color_rgb=None, font_name=THAI_FONT):
    """Apply Thai font family (ascii/hAnsi/eastAsia/cs), size, bold, and color to a run."""
    run.font.name = font_name
    try:
        rPr = run._element.get_or_add_rPr()
        rFonts = OxmlElement('w:rFonts')
        rFonts.set(qn('w:ascii'), font_name)
        rFonts.set(qn('w:hAnsi'), font_name)
        rFonts.set(qn('w:eastAsia'), font_name)
        rFonts.set(qn('w:cs'), font_name)
        rPr.insert(0, rFonts)
    except Exception:
        pass
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    if color_rgb:
        run.font.color.rgb = RGBColor(*color_rgb)


def add_cell_text(cell, text, size_pt=11, bold=False, align=WD_ALIGN_PARAGRAPH.CENTER, font_name=THAI_FONT):
    """Replace table cell contents with formatted Thai paragraph text."""
    for para in cell.paragraphs:
        for run in para.runs:
            run.text = ''
        para.text = ''
    para = cell.paragraphs[0] if cell.paragraphs else cell.add_paragraph()
    para.alignment = align
    para.paragraph_format.space_before = Pt(0)
    para.paragraph_format.space_after = Pt(0)
    run = para.add_run(str(text) if text is not None else '')
    set_thai_run_font(run, size_pt, bold=bold, font_name=font_name)
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
