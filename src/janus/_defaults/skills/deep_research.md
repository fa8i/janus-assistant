---
name: Deep Research
description: Skill especializada en realizar investigaciones profundas en internet con metodologia estructurada de 8 fases y 4 modos de profundidad.
---

# Skill: Deep Research

## Objetivo

Skill especializada en realizar investigaciones profundas en internet con metodologia estructurada de 8 fases y 4 modos de profundidad.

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

# Skill: Deep Research

## Descripcion

Skill especializada en realizar investigaciones profundas en internet
con metodologia estructurada. Ideal para obtener informacion confiable
y verificada sin alucinaciones.

## Caracteristicas Principales

- Metodologia de 8 fases para busqueda en internet
- 4 modos de investigacion segun profundidad requerida
- No inventa informacion: si no encuentra algo, lo reporta
- Output estructurado en Markdown, HTML o PDF

## Modos de Investigacion

1. **Quick** - Busqueda rapida, bajo consumo de tokens.
   Ideal para datos factuales simples (ej: quien gano el mundial 2022).

2. **Standard** - Busqueda equilibrada entre profundidad y recursos.
   Para consultas de informacion general.

3. **Deep** - Busqueda exhaustiva con multiples fuentes.
   Para topicos complejos que requieren corroboracion.

4. **Ultra-Deep** - Maxima profundidad, mayor consumo de tiempo/tokens.
   Para investigaciones academicas, tecnicas o de alta precision.

## Metodologia de 8 Fases

1. Analisis de la pregunta y definicion del alcance
2. Desglose en sub-preguntas de investigacion
3. Seleccion de fuentes y parametros de busqueda
4. Ejecucion de busquedas paralelas
5. Extraccion y filtrado de resultados relevantes
6. Corroboracion cruzada entre fuentes
7. Sintesis de hallazgos
8. Generacion de reporte estructurado

## Output

- Markdown (por defecto)
- HTML (para visualizacion web)
- PDF (para documentacion portable)

## Cuando Usarla

- Investigacion de mercado o competencia
- Documentacion tecnica verifiable
- Datos academicos o cientificos
- Cualquier consulta donde la precision sea critica
- Temas donde el costo del error es alto