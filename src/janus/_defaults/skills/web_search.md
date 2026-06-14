---
name: Web Search Operations
description: Buscar informacion en la web usando MCP, validar fuentes y responder de forma breve.
---

# Skill: Web Search Operations

Usa esta skill cuando el usuario pida busqueda de informacion en la web.

## Objetivo

- Obtener informacion de la web usando herramientas disponibles en runtime.
- Priorizar conectores MCP de busqueda antes de fallback HTTP.
- Responder con evidencia verificable y formato corto para CLI.

## Herramientas a usar

- `mcp_connectors_list_tool`
- `mcp_connector_test_tool`
- `mcp_proxy_tool`
- `mcp_install_tool` (si falta dependencia MCP)
- `mcp_connector_upsert_tool`
- `mcp_connector_enable_tool`
- `http_request_tool` (solo fallback)

## Flujo obligatorio

1. Identifica si la tarea requiere informacion actual (busqueda web/noticias/estado en vivo).
2. Lista conectores MCP y verifica si existe un conector de busqueda habilitado.
3. Si existe, prueba `tools/list` con `mcp_connector_test_tool`.
4. Si el test pasa, usa `mcp_proxy_tool` para ejecutar la busqueda.
5. Si el test falla por dependencia ausente y el usuario lo permite, instala con `mcp_install_tool`, registra/ajusta conector y vuelve a probar.
6. Solo si MCP no esta disponible y el usuario autoriza, usa `http_request_tool` como fallback.
7. Al responder, separa claramente hechos obtenidos de inferencias.

## Reglas de validacion

- No afirmar que el conector esta operativo sin `tools/list` exitoso.
- No presentar resultados sin fuente.
- No mezclar fuentes no verificadas como si fueran oficiales.
- Si hay error, reportar fase exacta: install, register, enable, test, call.

## Formato de respuesta

- Respuesta breve en texto plano.
- Incluir: estado, fuentes clave, resultado resumido.
- Si falta permiso o credencial, pedir solo el dato minimo necesario.

## Manejo de errores

- `permission_required`: pedir aprobacion y reintentar.
- `connector disabled`: habilitar con `mcp_connector_enable_tool`.
- `command not found`: instalar dependencia con `mcp_install_tool`.
- `api key missing`: indicar variable requerida sin exponer secretos.

## Cierre esperado

- Confirmar que la respuesta se basa en herramientas ejecutadas.
- Si hubo fallback, indicarlo explicitamente.
- Ofrecer siguiente accion util solo si aporta valor.
