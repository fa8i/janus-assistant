---
name: Generacion Profesional de PDFs
description: Crear informes PDF profesionales con ReportLab Platypus (principal), fpdf2 (rapido) y manipular PDFs con pypdf/pdfplumber. Incluye templates reutilizables, headers/footers por pagina, tablas, estilos y buenas practicas.
---

# Skill: Generacion Profesional de PDFs

## Objetivo

Crear informes PDF profesionales con ReportLab Platypus (principal), fpdf2 (rapido) y manipular PDFs con pypdf/pdfplumber. Incluye templates reutilizables, headers/footers por pagina, tablas, estilos y buenas practicas.

## Cuando usar

- Cuando el usuario pida esta capacidad de forma explicita o implícita.
- Cuando una tarea dependa de este flujo para completarse bien.

## Herramientas y recursos

- Enumera herramientas concretas del runtime que deben usarse.
- Incluye conectores MCP, tools locales y/o APIs necesarias.
- Indica credenciales o variables requeridas sin exponer secretos.

## Flujo paso a paso

1. Confirmar objetivo y criterio de exito.
2. Validar precondiciones (permisos, conectividad, archivos, credenciales).
3. Ejecutar herramientas en orden con verificaciones intermedias.
4. Validar resultado final con una prueba real.
5. Entregar salida breve para CLI con estado y evidencia.

## Validacion y criterios de exito

- Definir que prueba confirma que el flujo funciono.
- No declarar exito sin evidencia de tool output.
- Si falla, reportar fase exacta y accion correctiva.

## Manejo de errores

- permission_required: pedir aprobacion y reintentar.
- dependencia ausente: instalar por flujo controlado.
- credencial ausente: pedir solo el dato minimo.
- timeout/conector caido: reintento acotado y diagnostico corto.

## Formato de salida

- Texto plano y breve (CLI).
- Incluir estado, accion ejecutada, resultado clave y siguiente paso util.
- No usar markdown decorativo ni respuestas extensas.

## Instrucciones especificas de esta skill

# Skill: Generacion Profesional de PDFs

## Stack de herramientas (por orden de prioridad)

| Herramienta | Para qué | Prioridad |
|-------------|----------|-----------|
| **reportlab** (Platypus) | Crear PDFs profesionales con flujo de texto, tablas, estilos, headers/footers | **Principal** |
| **fpdf2** | PDFs muy simples y rapidos (1-2 paginas, sin estructura compleja) | Alternativa rapida |
| **pypdf** | Leer, mergear, dividir, rotar, encriptar PDFs existentes | Manipulacion |
| **pdfplumber** | Extraer texto y tablas de PDFs con presercion de layout | Extraccion |

## Reglas de calidad OBLIGATORIAS

1. Usar **Platypus** por defecto para cualquier PDF de mas de 1 pagina o con estructura (titulos, secciones, tablas). No usar fpdf2 para informes serios.

2. **NUNCA** mezclar `canvas.drawString` con flowables de Platypus en el mismo documento. Los flowables se renderizan automaticamente, el canvas dibuja en coordenadas fijas. Si necesitas texto en canvas (headers/footers), usa solo a traves del callback `onPage`.

3. **Headers y footers SIEMPRE via `onPage` callback de PageTemplate**, nunca dentro del contenido. El callback recibe `(canvas, doc)` y se ejecuta en CADA pagina automaticamente.

4. **No dibujar线条 (lines) ni separadores con `canvas.line()` justo despues de un `cell()` en fpdf2** — la linea se pisa con el siguiente elemento. En fpdf2, dibujar separadores siempre ANTES de escribir el texto o en una posicion Y calculada con margen.

5. Verificar el PDF generado: contar paginas, comprobar que no hay solapamientos entre header/footer y contenido, que las tablas no se rompen mal.

6. Si el PDF tiene muchas paginas (>10), usar `allowSplitting=True` en SimpleDocTemplate o BaseDocTemplate.

## Estructura tipica de un script de generacion

```python
# ============================================================
# 1. IMPORTS
# ============================================================
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer,
    PageBreak, Table, TableStyle, Image, KeepTogether, Frame,
    PageTemplate, BaseDocTemplate)
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm, cm
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT, TA_JUSTIFY
from datetime import datetime

# ============================================================
# 2. CONFIGURACION DEL DOCUMENTO
# ============================================================
MARGEN = 2 * cm
ANCHO, ALTO = A4

# ============================================================
# 3. PALETA DE COLORES (definir al inicio)
# ============================================================
COLOR_PRIMARIO = colors.HexColor("#1a237e")    # Azul oscuro
COLOR_SECUNDARIO = colors.HexColor("#283593")
COLOR_HEADER_TABLA = colors.HexColor("#1a237e")
COLOR_FONDO_TABLA = colors.HexColor("#f5f5f5")
COLOR_TEXTO = colors.HexColor("#333333")
COLOR_GRIS = colors.HexColor("#888888")
COLOR_BORDE = colors.HexColor("#cccccc")

# ============================================================
# 4. HEADER Y FOOTER (callbacks onPage)
# ============================================================
def header_footer(canvas, doc):
    """Dibuja header y footer en CADA pagina.
    Este callback se ejecuta automaticamente en cada pagina.
    NO dibujar nada de esto en el contenido principal."""
    canvas.saveState()

    # --- HEADER ---
    canvas.setFont("Helvetica-Bold", 9)
    canvas.setFillColor(COLOR_PRIMARIO)
    canvas.drawString(MARGEN, ALTO - 1.5*cm, "TITULO DEL INFORME")

    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(COLOR_GRIS)
    canvas.drawRightString(ANCHO - MARGEN, ALTO - 1.5*cm, "Confidencial")

    # Linea separadora del header (dibujar ANTES de donde va el contenido)
    canvas.setStrokeColor(COLOR_PRIMARIO)
    canvas.setLineWidth(0.5)
    canvas.line(MARGEN, ALTO - 1.8*cm, ANCHO - MARGEN, ALTO - 1.8*cm)

    # --- FOOTER ---
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(COLOR_GRIS)
    canvas.drawString(MARGEN, 1.5*cm,
        f"Generado el {datetime.now().strftime('%d/%m/%Y')}")
    canvas.drawRightString(ANCHO - MARGEN, 1.5*cm,
        f"Pagina {doc.page}")

    # Linea separadora del footer
    canvas.setStrokeColor(COLOR_BORDE)
    canvas.setLineWidth(0.3)
    canvas.line(MARGEN, 1.8*cm, ANCHO - MARGEN, 1.8*cm)

    canvas.restoreState()


def header_footer_portada(canvas, doc):
    """Header/footer para portada (mas simple o sin nada)."""
    canvas.saveState()
    # Footer minimo solo con fecha
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(COLOR_GRIS)
    canvas.drawString(MARGEN, 1.5*cm,
        f"Generado el {datetime.now().strftime('%d/%m/%Y')}")
    canvas.restoreState()

# ============================================================
# 5. DEFINIR FRAMES Y TEMPLATES
# ============================================================
# Frame: area donde fluye el contenido
# Parametros: x, y, width, height (desde abajo izquierda)
frame_contenido = Frame(
    MARGEN,                    # x (izquierda)
    2.5 * cm,                  # y (abajo) - deja espacio para footer
    ANCHO - 2 * MARGEN,        # width
    ALTO - 5 * cm,             # height - deja espacio para header y footer
    id="normal"
)

frame_portada = Frame(
    MARGEN,
    2 * cm,
    ANCHO - 2 * MARGEN,
    ALTO - 4 * cm,
    id="portada"
)

# Templates (uno para portada, otro para contenido)
template_portada = PageTemplate(
    id="portada",
    frames=frame_portada,
    onPage=header_footer_portada
)

template_contenido = PageTemplate(
    id="contenido",
    frames=frame_contenido,
    onPage=header_footer
)

# ============================================================
# 6. CLASE DOCUMENTO PERSONALIZADA
# ============================================================
class InformePDF(BaseDocTemplate):
    def __init__(self, filename, **kwargs):
        super().__init__(filename, **kwargs)
        # El orden importa: portada primero, luego contenido
        self.addPageTemplates([template_portada, template_contenido])

# ============================================================
# 7. ESTILOS DE TEXTO
# ============================================================
def crear_estilos():
    styles = getSampleStyleSheet()

    styles.add(ParagraphStyle(
        "TituloPortada",
        fontName="Helvetica-Bold",
        fontSize=28,
        leading=34,
        alignment=TA_CENTER,
        textColor=COLOR_PRIMARIO,
        spaceAfter=20
    ))

    styles.add(ParagraphStyle(
        "SubtituloPortada",
        fontName="Helvetica",
        fontSize=14,
        leading=18,
        alignment=TA_CENTER,
        textColor=COLOR_GRIS,
        spaceAfter=40
    ))

    styles.add(ParagraphStyle(
        "TituloSeccion",
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=20,
        textColor=COLOR_PRIMARIO,
        spaceBefore=16,
        spaceAfter=8
    ))

    styles.add(ParagraphStyle(
        "Subseccion",
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=15,
        textColor=COLOR_SECUNDARIO,
        spaceBefore=12,
        spaceAfter=6
    ))

    styles.add(ParagraphStyle(
        "Cuerpo",
        fontName="Helvetica",
        fontSize=10,
        leading=13.5,
        textColor=COLOR_TEXTO,
        spaceAfter=6,
        alignment=TA_JUSTIFY
    ))

    styles.add(ParagraphStyle(
        "CuerpoSmall",
        fontName="Helvetica",
        fontSize=8.5,
        leading=11,
        textColor=COLOR_TEXTO,
        spaceAfter=4
    ))

    styles.add(ParagraphStyle(
        "Destacado",
        fontName="Helvetica",
        fontSize=11,
        leading=14,
        textColor=COLOR_PRIMARIO,
        spaceAfter=8,
        leftIndent=12,
        borderWidth=0,
        borderPadding=0
    ))

    return styles

# ============================================================
# 8. FUNCIONES AYUDANTES
# ============================================================
def crear_tabla(datos, col_widths=None, header=True):
    """Crea una tabla con estilo profesional.
    datos: lista de listas. Primera fila = cabecera si header=True.
    col_widths: lista de anchos o None para auto.
    """
    estilo = [TableStyle([
        # Estilo cabecera
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_HEADER_TABLA),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 9),
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        # Estilo filas de datos
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 1), (-1, -1), 8.5),
        ("ALIGN", (0, 1), (-1, -1), "CENTER"),
        # Bordes y fondos
        ("GRID", (0, 0), (-1, -1), 0.5, COLOR_BORDE),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
            [colors.white, COLOR_FONDO_TABLA]),
        # Padding
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ])]

    if not header:
        # Sin cabecera: no aplicar estilo de cabecera
        estilo = [TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
            ("FONTSIZE", (0, 0), (-1, -1), 8.5),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("GRID", (0, 0), (-1, -1), 0.5, COLOR_BORDE),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ])]

    tabla = Table(datos, colWidths=col_widths, repeatRows=1 if header else 0)
    tabla.setStyle(estilo)
    return tabla

def crear_espacio(altura=6):
    return Spacer(1, altura)

def salto_pagina():
    return PageBreak()

# ============================================================
# 9. EJEMPLO COMPLETO: INFORME CON PORTADA
# ============================================================
"""
EJEMPLO DE USO:

styles = crear_estilos()

doc = InformePDF("informe.pdf", pagesize=A4)

story = []

# --- PORTADA (usa NextPageTemplate para cambiar al template portada) ---
story.append(NextPageTemplate("portada"))
story.append(crear_espacio(120))  # Espacio vertical para centrar
story.append(Paragraph("TITULO DEL INFORME", styles["TituloPortada"]))
story.append(Paragraph("Subtitulo o descripcion", styles["SubtituloPortada"]))
story.append(crear_espacio(30))
story.append(Paragraph("Autor: Janus", styles["Cuerpo"]))
story.append(Paragraph(datetime.now().strftime("%d de %B de %Y"), styles["Cuerpo"]))
story.append(PageBreak())

# --- CONTENIDO (vuelve al template principal con header/footer) ---
story.append(NextPageTemplate("contenido"))

story.append(Paragraph("1. INTRODUCCION", styles["TituloSeccion"]))
story.append(Paragraph("Texto del informe...", styles["Cuerpo"]))

story.append(Paragraph("1.1 Subtitulo", styles["Subseccion"]))
story.append(Paragraph("Mas texto...", styles["Cuerpo"]))

# Tabla de ejemplo
datos = [
    ["Columna A", "Columna B", "Columna C"],
    ["Valor 1", "Valor 2", "Valor 3"],
    ["Valor 4", "Valor 5", "Valor 6"],
]
story.append(crear_tabla(datos, col_widths=[6*cm, 6*cm, 4*cm]))

story.append(PageBreak())

# --- CONSTRUIR ---
doc.build(story)
print(f"PDF generado: informe.pdf")
print(f"Paginas totales: {doc.page}")
"""

# ============================================================
# 10. VERIFICACION POST-GENERACION
# ============================================================
"""
Siempre verificar el PDF generado:

from pypdf import PdfReader

reader = PdfReader("informe.pdf")
print(f"Paginas: {len(reader.pages)}")
print(f"Tamano: {round(os.path.getsize('informe.pdf') / 1024, 1)} KB")

for i, page in enumerate(reader.pages):
    text = page.extract_text()[:100]
    print(f"Pagina {i+1}: {text[:60]}...")
"""

# ============================================================
# 11. FPDF2: SOLO PARA PDFS ULTRA-SIMPLES
# ============================================================
"""
Usar fpdf2 SOLO cuando sea un PDF de 1-2 paginas sin estructura compleja
ni headers/footers personalizados.

from fpdf import FPDF

pdf = FPDF()
pdf.add_page()
pdf.set_font("Helvetica", size=12)
pdf.cell(0, 10, "Hola Mundo", align="C")
pdf.output("simple.pdf")
"""

# ============================================================
# 12. MANIPULACION CON PYPDF
# ============================================================
"""
from pypdf import PdfReader, PdfWriter

# Merge
writer = PdfWriter()
for pdf_file in ["doc1.pdf", "doc2.pdf"]:
    reader = PdfReader(pdf_file)
    for page in reader.pages:
        writer.add_page(page)
with open("merged.pdf", "wb") as f:
    writer.write(f)

# Split
reader = PdfReader("input.pdf")
for i, page in enumerate(reader.pages):
    writer = PdfWriter()
    writer.add_page(page)
    with open(f"pagina_{i+1}.pdf", "wb") as f:
        writer.write(f)
"""

# ============================================================
# 13. EXTRACCION CON PDFPLUMBER
# ============================================================
"""
import pdfplumber

with pdfplumber.open("documento.pdf") as pdf:
    for page in pdf.pages:
        text = page.extract_text()
        tables = page.extract_tables()
        for table in tables:
            for row in table:
                print(row)
"""