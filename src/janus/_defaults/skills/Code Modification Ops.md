---
name: Code Modification Ops
description: Modificar archivos de codigo con seguridad: backup, edicion, verificacion y limpieza.
---

# Skill: Code Modification Ops

## Objetivo

Modificar archivos de codigo (Python, shell, configuracion, etc.) de forma segura y verificable, minimizando el riesgo de romper el archivo original y asegurando que el resultado final funciona correctamente.

## Cuando usar

- El usuario pide modificar un archivo de codigo existente
- El usuario pide anadir, modificar o eliminar funcionalidad
- Cualquier edicion en archivos del repositorio que no sea creacion desde cero
- No usar para crear archivos nuevos desde cero (ahi no hace falta backup)

Excepcion importante: si el usuario pide crear o eliminar una runtime Python tool reusable, usar primero `tool_author_create_tool` o `tool_author_remove_tool`. No editar manualmente `src/janus/runtime/tools.py` ni `src/janus/runtime/tool_catalog.py` para una tool ordinaria salvo que el usuario pida refactor de infraestructura o las authoring tools fallen.

## Herramientas

- `tool_author_create_tool` - crear y registrar runtime tools generadas en el flujo oficial
- `tool_author_remove_tool` - eliminar solo runtime tools generadas, con confirmacion
- `fs_read_tool` - leer el archivo original y verificar resultado
- `fs_write_tool` - escribir cambios
- `fs_copy_tool` - crear backup
- `run_safe_command` - verificar sintaxis (py_compile, etc.)
- `create_script_tool` / `run_script_tool` - scripts auxiliares

## ⚠️ ADVERTENCIA CRITICA: fs_write_tool con mode="overwrite" + line_number

**NUNCA** usar `fs_write_tool` con `mode="overwrite"` y `line_number` juntos.

Aunque parezca que va a reemplazar solo esa linea, en realidad SOBREESCRIBE TODO EL ARCHIVO, dejando SOLO el contenido que pasaste. Es como si usaras `mode="overwrite"` sin mas. El `line_number` se ignora en este modo.

**Comportamiento real de cada modo:**
- `mode="overwrite"` SIN `line_number`: Reemplaza el archivo completo por el nuevo contenido. USO: solo cuando escribes el archivo entero desde cero o reconstruido.
- `mode="overwrite"` CON `line_number`: PELIGRO - sobreescribe el archivo completo ignorando `line_number`. NO USAR NUNCA.
- `mode="insert"` CON `line_number`: Anade contenido ANTES de la linea especificada, conservando el resto del archivo.
- `mode="append"`: Anade contenido al final del archivo.

Para reemplazar una linea o bloque especifico, NO USAR `fs_write_tool` con `overwrite`. Usar:
1. Leer el archivo completo con `fs_read_tool`
2. Hacer la sustitucion en el contenido (en contexto, con Python)
3. Escribir el archivo completo con `fs_write_tool` modo `overwrite` SIN `line_number`

O mejor: usar un script Python auxiliar con `create_script_tool` que lea, modifique y escriba.

## Flujo paso a paso

### 1. Leer la skill de Code Modification Ops

Si vas a modificar codigo, LEE ESTA SKILL primero con `skill_read_tool`. No improvisar.

### 1.1. Si la tarea es crear o eliminar una runtime tool

Usar el flujo dedicado:
1. Para crear: llamar `tool_author_create_tool` con `name`, `description`, `parameters_json`, `implementation_code`, `scope`, `category` y `overwrite` si aplica.
2. Para eliminar: llamar `tool_author_remove_tool` con `name` y `confirmation_phrase="REMOVE <name>"`.
3. No crear backups manuales: estas tools hacen rollback atomico si falla validacion o `py_compile`.
4. Informar que la tool queda disponible en el siguiente turno tras el reload post-respuesta.
5. Solo si las authoring tools fallan por un bug real, continuar con el flujo manual de esta skill.

Las authoring tools no pueden eliminarse a si mismas ni borrar tools core; solo eliminan tools generadas dentro de los bloques controlados.

### 2. Leer el archivo original

Usar `fs_read_tool` para obtener el contenido completo o el rango relevante.

### 3. Crear backup ANTES de tocar nada

**REGLAS DE ORO:**
- Backup SIEMPRE antes de la primera modificacion
- Usar `fs_copy_tool(source_path=original, destination_path=original + ".bak", overwrite=True)`
- Si el backup previo existe, se sobreescribe (es el estado pre-cambio)
- Verificar que el backup se creo con `fs_info_tool`

**NUNCA** hacer una edicion sin backup previo. Si la edicion falla, restaurar desde backup.

### 4. Planificar el cambio

Identificar exactamente:
- Que lineas o bloques cambiar (numeros de linea)
- Cambios en contexto (no solo lineas, porque las lineas pueden cambiar)
- Si el cambio afecta a otras partes del codigo (imports, dependencias, llamadas)
- Estrategia de escritura (ver punto 5)

### 5. Ejecutar el cambio de forma segura

**OPCION A - Reemplazar archivo completo (recomendada para cambios pequeños):**
1. Leer el archivo original con `fs_read_tool`
2. Construir el nuevo contenido completo en memoria (con el cambio aplicado)
3. Escribir con `fs_write_tool` modo `overwrite` SIN `line_number`

**OPCION B - Insertar lineas (para anadir al inicio/medio de un archivo):**
Usar `fs_write_tool` con `mode="insert"` y `line_number`.

**OPCION C - Script auxiliar (recomendada para cambios complejos):**
Crear script Python en sandbox/ que:
1. Lea el archivo
2. Aplique la sustitucion
3. Escriba el archivo
4. Ejecutarlo con `run_script_tool`

### 6. Verificar sintaxis

Para Python:
```bash
python3 -c "import py_compile; py_compile.compile('ruta/al/archivo.py', doraise=True); print('OK')"
```

Para shell: `bash -n archivo.sh`
Para JSON: `python3 -c "import json; json.load(open('archivo.json')); print('OK')"`

SIEMPRE verificar sintaxis antes de dar el cambio por completado.

### 7. Verificar logica

Si el cambio lo permite, hacer pruebas:
- Importar el modulo y comprobar que carga sin errores (`python3 -c "import modulo"`)
- Ejecutar tests unitarios si existen
- Verificar que el output esperado es correcto

Si la verificacion falla:
1. Restaurar desde backup: `fs_copy_tool(source=archivo.bak, destination=archivo, overwrite=True)`
2. Informar del error
3. No insistir sin entender la causa

### 8. Confirmar resultado

- Limpiar archivos temporales del sandbox
- Informar al usuario: que archivo, que cambio, ruta del backup, estado de verificacion

## Criterios de exito

- Backup creado antes de cualquier modificacion
- Sintaxis validada sin errores
- Cambio realiza lo que el usuario pidio
- Sin archivos temporales huerfanos

## Manejo de errores

- Fallo al crear backup: NO continuar con la edicion
- Error de sintaxis post-edicion: restaurar desde backup, informar del error
- Si el archivo se corrompio: restaurar desde backup
- Error de escritura: informar al usuario del problema concreto
