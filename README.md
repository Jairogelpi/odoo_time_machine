<p align="center">
  <img src="odoo_rewind/static/description/banner.png" alt="Odoo Time Machine — Safe Restore & AI Airbag" width="100%" />
</p>

<h1 align="center">Odoo Time Machine (<code>odoo_rewind</code>)</h1>

<p align="center">
  <strong>Máquina del Tiempo Empresarial, Restauración Segura ERP, Modo Prueba en Vivo y Airbag Automático para Agentes IA en Odoo 20, Community y Enterprise.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Odoo-20.0%20Community%20%26%20Enterprise-714B67?style=flat-square" alt="Odoo 20.0 Community and Enterprise" />
  <img src="https://img.shields.io/badge/Python-3.12%20%7C%203.14-3776AB?style=flat-square" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/Frontend-Owl%203-017E84?style=flat-square" alt="Owl 3" />
  <img src="https://img.shields.io/badge/PostgreSQL-17%20Savepoint%20Dry--Run-336791?style=flat-square" alt="PostgreSQL 17" />
  <img src="https://img.shields.io/badge/Tests-43%20%2F%2043%20Passing-137333?style=flat-square" alt="43/43 Tests Passing" />
  <img src="https://img.shields.io/badge/Integrity-SHA--256%20Chain-0F52BA?style=flat-square" alt="SHA-256 Chain" />
  <img src="https://img.shields.io/badge/License-OPL--1-141E28?style=flat-square" alt="License OPL-1" />
</p>

---

## Tabla de Contenidos

1. [Qué es Odoo Time Machine y por qué existe](#1-qué-es-rewind-for-odoo-20-y-por-qué-existe)
2. [Comparativa frente a competidores y Odoo 20 nativo](#2-comparativa-frente-a-competidores-y-odoo-20-nativo)
3. [Guía de Uso Paso a Paso (con capturas reales de Odoo 20)](#3-guía-de-uso-paso-a-paso-con-capturas-reales-de-odoo-20)
4. [Arquitectura Interna y Mapa Completo del Código](#4-arquitectura-interna-y-mapa-completo-del-código)
5. [Motor Universal y Guardrails ERP (15 modelos + Guardrail Universal)](#5-motor-universal-y-guardrails-erp-15-modelos--guardrail-universal)
6. [Seguridad, Roles (`ir.access.csv`), Multiempresa y Cadena SHA-256](#6-seguridad-roles-iraccesscsv-multiempresa-y-cadena-sha-256)
7. [Integración Nativa con Agentes IA y MCP de Odoo 20](#7-integración-nativa-con-agentes-ia-y-mcp-de-odoo-20)
8. [Referencia Completa de Endpoints HTTP / JSON-RPC](#8-referencia-completa-de-endpoints-http--json-rpc)
9. [Instalación, Configuración y Suite de 43 Tests](#9-instalación-configuración-y-suite-de-43-tests)

---

## 1. Qué es Odoo Time Machine y por qué existe

En un ERP en producción los errores ocurren todos los días: alguien borra un presupuesto con 15 líneas, una importación Excel sobrescribe 2.000 precios, un consultor rompe una vista en Odoo Studio, o un **Agente IA de Odoo 20** modifica registros por error.

El Chatter nativo de Odoo solo guarda texto plano (no permite deshacer ni recupera borrados), y los módulos clásicos de historial son tablas técnicas que **pueden corromper la contabilidad o el inventario** al revertir a ciegas una factura publicada o un albarán entregado.

**Odoo Time Machine** resuelve el problema desde la raíz combinando **dos capas**:

1. **Un Motor Universal ORM** que funciona sobre **cualquier modelo de Odoo** (nativo, de terceros o custom `x_*` de Studio): captura cambios agrupados por transacción, salva subgrafos enteros antes de `ON DELETE CASCADE`, repara referencias entrantes (`SET NULL`), cose el historial ante nuevos IDs y simula cada restauración con un `SAVEPOINT` real de PostgreSQL antes de tocar un solo byte.
2. **Una Capa de Inteligencia ERP y UX Hipersimple**: 15 Guardrails de negocio + Guardrail Universal que impiden corromper facturas, pagos, bancos, almacén/lotes, nóminas o documentos firmados (ofreciendo compensación legal en 1 clic), envueltos en una interfaz en lenguaje humano sin jerga técnica.

---

## 2. Comparativa frente a competidores y Odoo 20 nativo

| Capacidad | Odoo 20 Nativo | Módulos clásicos (p. ej. Change History Pro) | **Odoo Time Machine** |
| :--- | :---: | :---: | :---: |
| Historial automático por transacción (`commit`) | Solo texto en Chatter | Sí | **Sí (con compresión neta, cero falsos conflictos)** |
| Historial unificado padre + líneas `One2many` | No | Limitado | **Sí (cabecera + líneas en un solo timeline)** |
| Recuperación de borrados `ON DELETE CASCADE` | No | Pierde líneas en cascada | **Sí (captura pre-`unlink`: líneas, M2M, chatter y adjuntos)** |
| Reparación automática de referencias entrantes (`SET NULL`) | No | No | **Sí (reconecta enlaces desde CRM, Proyectos, etc.)** |
| Continuidad de identidad (`old_id ↔ new_id`) | No | No (se corta el historial) | **Sí (`rewind.identity.map`)** |
| Simulación real `SAVEPOINT` (*Dry-Run*) antes de restaurar | No | No | **Sí (mide impacto real en PostgreSQL y hace rollback)** |
| Guardrails Contables / Stock / Lotes / Nóminas / TPV / Firma | N/A | No (corrompe `posted→draft` y `done→ready`) | **Sí (15 modelos ERP + Guardrail Universal + compensación 1 clic)** |
| **Modo Prueba en Vivo** (*What-If Sandbox* sin staging) | No (requiere rama Odoo.sh) | No | **Sí (2 botones: Guardar cambios / Descartar todo)** |
| **Deshacer por Persona, Hora, Importación o IA** | No | Registro a registro | **Sí (recuperación completa por incidente en 1 clic)** |
| **Foto de Configuración / Safe Studio** | No | No | **Sí (revierte vistas/permisos sin tocar ventas ni facturas)** |
| **Zero-Config AI & MCP Auto-Airbag** (Odoo 20) | No | No | **Sí (checkpoint automático en cada llamada de Agente IA)** |
| **Certificado Forense PDF/HTML sellado con SHA-256** | No | No | **Sí (en 1 clic desde cualquier formulario)** |
| Anti-escalada de privilegios + aislamiento multiempresa | N/A | Parcial | **Sí (`check_access` estricto + `ir.access.csv` multiempresa)** |

---

## 3. Guía de Uso Paso a Paso (con capturas reales de Odoo 20)

### 3.1 Centro de Recuperación Hipersimple (*¿Qué necesitas arreglar?*)

Al abrir la aplicación **Odoo Time Machine**, el usuario no ve tablas técnicas de commits ni hashes JSON. Entra en una pantalla limpia con **3 grandes botones en lenguaje cotidiano**:

1. **Me equivoqué hace un momento** — Lista tus últimos cambios recientes con un botón **Deshacer** en 1 clic.
2. **Alguien borró algo importante** — Muestra todos los documentos eliminados con su contador exacto de líneas protegidas y enlaces externos, listos para **Recuperar completo** (individualmente o todos a la vez).
3. **Deshacer por persona, importación o IA** — Filtra por usuario concreto, *Importación Excel / CSV* o *Agente de IA* y por ventana temporal (*Últimos 15 min*, *Última hora*, *Hoy*, *Últimas 24 h*), muestra el resumen de impacto y deshace el incidente entero omitiendo automáticamente cualquier documento protegido por Guardrail.

![Centro de Recuperación Hipersimple de Odoo Time Machine](docs/screenshots/01_recovery_home.png)

---

### 3.2 Modo Técnico / Auditoría: Salud ERP y Foto de Configuración (Safe Studio)

Los administradores, auditores y partners pueden activar el interruptor discreto **`Modo técnico / Auditoría`** (arriba a la derecha). Al activarlo se despliegan sin ensuciar la vista diaria:

- **Barra de accesos de auditoría:** *Interactive Demo Lab*, *Commits SHA-256*, *Timeline global*, *Bulk Undo & IA*, *Aprobaciones*, *Alertas Guardrail* y *Modelos rastreados*.
- **Partner Recoverability Health Score (`Salud ERP: 100%`):** audita en vivo cuántos modelos Core ERP están protegidos, verifica la cadena criptográfica SHA-256, el estado del **AI Auto-Airbag** y detecta automáticamente **modelos custom o de terceros con hijos `ON DELETE CASCADE`** para protegerlos en 1 clic (**`Proteger modelos descubiertos`**).
- **Foto de Configuración / Odoo Studio:** pulsa **`Crear foto de configuración`** antes de tocar vistas XML, permisos (`ir.access`), automatizaciones, tarifas o impuestos. Si algo se rompe, **`Volver a esta foto (sin tocar ventas/facturas)`** revierte únicamente la configuración técnica dejando intactos el 100 % de los pedidos, facturas y contactos creados mientras tanto.

![Modo Técnico: Salud ERP y Foto de Configuración](docs/screenshots/02_tech_health_studio.png)

---

### 3.3 Modo Prueba en Vivo (*What-If Sandbox* sin staging)

Pulsa **`Activar Modo Prueba`** (desde el Centro de Recuperación o desde el icono global de Odoo Time Machine en la barra superior de Odoo). Aparece una cinta fija en la parte superior de todas las pantallas:

> **`Modo Prueba activo · X cambio(s) capturado(s) · toca cualquier pantalla sin miedo · [Guardar cambios] [Descartar todo]`**

Puedes navegar por Contactos, Ventas, Productos o Tarifas y hacer cambios reales para ver el resultado exacto. Al terminar:
- **`Descartar todo`** revierte en orden inverso todos los cambios, creaciones y borrados de la sesión (respetando los Guardrails ERP).
- **`Guardar cambios`** cierra la sesión y conserva lo que has hecho.

![Modo Prueba en Vivo activo sobre un formulario real de Odoo 20](docs/screenshots/03_sandbox_ribbon.png)

---

### 3.4 Time Machine Lateral (`Alt+Z`), Inspector de 1 Campo y Clonar como Borrador

En **cualquier formulario rastreado** de Odoo (Contactos, Ventas, Productos, Facturas, Proyectos, modelos custom…), Odoo Time Machine añade dos píldoras discretas junto al menú de acciones:

- **`Historial [N]` (atajo de teclado `Alt+Z`):** abre un cajón lateral deslizante sin sacarte de tu pantalla con:
  - **Puntos Seguros con nombre (*Bookmarks*):** escribe p. ej. *"Antes de negociar descuento"* y guarda un punto de referencia en 1 clic.
  - **Slider temporal interactivo (`V1 ──●── Vn`):** desliza entre versiones viendo el diff visual (rojo tachado → verde nuevo).
  - **Simular (Dry-Run)** con mapa visual de impacto en 3 bloques antes de restaurar.
  - **Restaurar a esta versión** (actualiza el formulario al instante).
  - **Clonar como nuevo borrador:** ideal cuando un pedido ya está confirmado/facturado y el cliente pide un nuevo presupuesto igual a como estaba la versión `V1`.
  - **Solicitar aprobación al responsable (*Maker-Checker*):** si el usuario no tiene permisos o hay un Guardrail, envía una solicitud con el informe Dry-Run adjunto para que el administrador apruebe y ejecute en 1 clic.
- **`Campos [M]` (Inspector micro-campo estilo Google Sheets):** ilumina directamente en azul sobre el formulario los campos que han cambiado; al pulsar sobre uno, muestra su micro-historial y permite restaurar **ese único campo** sin tocar el resto del registro.

![Cajón lateral Time Machine abierto sobre un formulario de Odoo 20](docs/screenshots/04_form_time_machine_drawer.png)

---

### 3.5 Certificado Forense de Auditoría en 1 Clic (sellado con SHA-256)

Desde el botón **`Certificado`** en la cabecera del cajón Time Machine (`Alt+Z`), Odoo Time Machine genera instantáneamente un informe limpio, optimizado para impresión/PDF (`Imprimir / Guardar PDF`), pensado para auditorías ISO 27001, inspecciones fiscales o disputas con clientes:

- Identificación de empresa, modelo, registro, emisor y fecha UTC.
- Continuidad de identidad (todos los IDs enlazados si el registro fue borrado y restaurado).
- Estado verificado en vivo de la cadena criptográfica (`CADENA SHA-256 ÍNTEGRA VERIFICADA`) + **huella SHA-256 propia del documento**.
- Tabla cronológica completa (*Fecha UTC · Usuario/Origen · Operación · Detalle Antes → Después · Commit/Hash*) y sección de alertas de seguridad asociadas.

![Certificado Forense de Trazabilidad ERP sellado con SHA-256](docs/screenshots/05_forensic_certificate.png)

---

### 3.6 Interactive Demo Lab (7 escenarios ERP reales en vivo)

Accesible desde **Odoo Time Machine → Interactive Demo Lab** (o desde el Modo Técnico). Permite demostrar en vivo a clientes o partners los 7 escenarios clave ejecutándolos realmente contra PostgreSQL (con botón **1. Ejecutar incidente** y **2. Resolver con Odoo Time Machine**):

1. Borrado `ON DELETE CASCADE` + reparación de referencias entrantes.
2. Bloqueo de factura publicada/cobrada + Nota de Crédito legal en 1 clic.
3. Bloqueo de albarán `Done` con Lotes/Series + devolución conservando `lot_id`.
4. Viaje en el tiempo (*Time Machine*) y detección de dependencias semánticas.
5. Deshacer masivo (*Bulk Undo*) de un error de Agente IA o importación Excel.
6. Detección criptográfica de manipulación SQL directa (`Tamper Detection SHA-256`).
7. Bloqueo anti-escalada de privilegios ACL (*Security*).

![Interactive Demo Lab con 7 escenarios ERP en vivo](docs/screenshots/06_demo_studio.png)

---

### 3.7 Integraciones cotidianas invisibles en todo Odoo

- **Caja Negra global en la barra superior (*Systray*):** acceso instantáneo desde cualquier pantalla a tus últimas acciones, activación del *Modo Prueba* y recuperación rápida de la Papelera.
- **Toast flotante de 12 segundos al borrar (estilo Gmail):** cuando borras cualquier registro desde Odoo, aparece una barra flotante abajo con botón **`Deshacer`** en 1 clic (recupera cabecera, líneas, adjuntos y enlaces antes de que te des cuenta).
- **Chatter reversible nativo:** extiende `mail.Chatter` de Odoo 20 añadiendo una franja limpia con las últimas versiones y botón rápido de reversión/comparación.
- **Escudo Pre-Flight en vistas de lista (`web.ListView`):** al seleccionar múltiples registros en una lista, muestra un distintivo discreto recordando que cualquier edición o borrado masivo está protegido por Odoo Time Machine.

---

## 4. Arquitectura Interna y Mapa Completo del Código

### 4.1 Diagrama de Capas

```mermaid
flowchart TB
    subgraph L5["Capa 5 · Frontend Owl 3 (static/src/components/)"]
        RH["recovery_home.js/.xml<br/>Centro 3 botones + Health + Studio Snapshot"]
        FD["form_rewind_drawer.js/.xml<br/>Píldora Alt+Z + Inspector Campo + Certificado"]
        FU["floating_undo_bar.js/.xml<br/>Cinta Modo Prueba + Toast 12s"]
        SY["rewind_systray.js/.xml<br/>Caja negra barra superior"]
        CH["chatter_rewind_strip.js/.xml · list_shield_banner.xml<br/>time_machine_panel.js · demo_studio.js"]
    end

    subgraph L4["Capa 4 · Controlador HTTP / JSON-RPC"]
        CT["controllers/main.py<br/>Rutas /odoo_rewind/*"]
    end

    subgraph L3["Capa 3 · Cerebro ERP y Servicios"]
        EN["rewind_engine.py<br/>Plan · Conflictos · Savepoint Dry-Run · Point-in-Time · Clone"]
        GR["rewind_guardrail.py<br/>15 Guardrails ERP + Guardrail Universal + Compensaciones"]
        SB["rewind_sandbox.py · rewind_config_snapshot.py<br/>Modo Prueba · Foto Studio"]
        FO["rewind_forensic.py · rewind_health.py · rewind_request.py<br/>Certificado SHA-256 · Health Score · Aprobaciones"]
        AI["rewind_ai.py · rewind_alert.py · rewind_demo.py<br/>4 Tools IA/MCP · Alertas · Demo Lab"]
    end

    subgraph L2["Capa 2 · Almacenamiento Inmutable y Papelera"]
        CM["rewind_commit.py<br/>Commits transaccionales + Cadena SHA-256"]
        CG["rewind_change.py<br/>Deltas comprimidos + Timeline unificado"]
        TR["rewind_trash.py<br/>Subgrafo pre-CASCADE + Referencias entrantes"]
        ID["rewind_identity.py<br/>Continuidad old_id ↔ new_id"]
        CF["rewind_config.py<br/>Modelos rastreados + Caché O(1) + Cron"]
    end

    subgraph L1["Capa 1 · Interceptores Automáticos"]
        HK["rewind_hooks.py<br/>BaseModel.create/write/unlink + MailThread.unlink (Batch)"]
        AB["rewind_ai_airbag.py<br/>ir.actions.server._ai_tool_run Auto-Airbag"]
    end

    PG[("PostgreSQL 17 + Odoo 20 ORM<br/>security/ir.access.csv")]

    L5 --> CT --> L3 --> L2
    L1 --> L2
    L2 --> PG
    L3 --> PG
```

### 4.2 Flujo de vida técnico de una operación

1. **Captura (`create` / `write` / `unlink`):**
   - `rewind_hooks.py` comprueba en caché O(1) (`rewind_config.py`) si el modelo está rastreado (cero consultas SQL en modelos no rastreados).
   - Para operaciones masivas (p. ej. importación de 10.000 registros), precarga metadatos de campos una sola vez por lote y hace inserción vectorizada.
   - Si hay múltiples `write` al mismo registro dentro de la misma transacción, `rewind_change.merge_write_delta()` colapsa el delta neto (evitando falsos auto-conflictos).
   - En `unlink`, `RewindMailThreadHook` se adelanta a `MailThread.unlink()` y `rewind_trash.py` captura recursivamente cabecera + hijos `ON DELETE CASCADE` + `Many2many` + mensajes de Chatter + `ir.attachment.raw` + todas las claves foráneas entrantes (`_collect_incoming_references`) **antes** de que PostgreSQL borre o ponga `NULL`.
   - `rewind_commit.py` agrupa todo en un único commit por transacción y sella `chain_hash = SHA-256(prev_hash + payload)`.

2. **Simulación y Restauración (`rewind_engine.py`):**
   - Analiza conflictos posteriores ignorando commits ya revertidos, detecta dependencias semánticas entre campos acoplados y consulta `rewind_guardrail.py`.
   - En **Dry-Run**, abre `with self.env.cr.savepoint():`, ejecuta realmente la restauración respetando los permisos del usuario (`check_access`, **sin escalada `sudo()`**), mide errores/impacto y fuerza un `rollback` limpio del savepoint.
   - En ejecución real, aplica cambios, restaura snapshots desde la papelera reparando referencias entrantes (sin sobrescribir reasignaciones manuales posteriores) y registra el mapeo en `rewind.identity.map`.

### 4.3 Inventario completo archivo por archivo

| Carpeta / Archivo | Responsabilidad exacta |
| :--- | :--- |
| [`__manifest__.py`](odoo_rewind/__manifest__.py) / [`__init__.py`](odoo_rewind/__init__.py) | Metadatos comerciales (`OPL-1`), assets Owl 3 y `post_init_hook` (auto-configura modelos ERP y herramientas IA al instalar). |
| [`models/rewind_hooks.py`](odoo_rewind/models/rewind_hooks.py) | Monkey-patch limpio y seguro de `BaseModel.create`, `write`, `unlink` y `MailThread.unlink` con captura por lotes. |
| [`models/rewind_ai_airbag.py`](odoo_rewind/models/rewind_ai_airbag.py) | Hook en `ir.actions.server._ai_tool_run` que envuelve automáticamente cualquier herramienta IA/MCP de Odoo 20 en un checkpoint `origin='ai_agent'`. |
| [`models/rewind_config.py`](odoo_rewind/models/rewind_config.py) | Modelo `rewind.model.config`, auto-descubrimiento ERP, caché O(1), menús contextuales `Action ⚙️` y cron de retención (`_cron_purge_expired_history`). |
| [`models/rewind_commit.py`](odoo_rewind/models/rewind_commit.py) | Modelo `rewind.commit`: agrupación transaccional, cadena SHA-256 (`verify_hash_chain`, `reanchor_hash_chain`), `rewind_checkpoint`, etiquetas automáticas de importación CSV/Excel y *Bulk Undo*. |
| [`models/rewind_change.py`](odoo_rewind/models/rewind_change.py) | Modelo `rewind.change`: deltas JSON, colapso neto (`merge_write_delta`), `company_id` y `get_unified_timeline()` (cabecera + hijos + linaje de identidad). |
| [`models/rewind_trash.py`](odoo_rewind/models/rewind_trash.py) | Modelo `rewind.trash.snapshot`: captura pre-`ON DELETE CASCADE`, escaneo y reparación de referencias entrantes, restauración de `ir.attachment.raw` y Chatter con `check_access` estricto. |
| [`models/rewind_identity.py`](odoo_rewind/models/rewind_identity.py) | Modelo `rewind.identity.map`: cose `old_res_id ↔ new_res_id` para que el historial jamás se rompa tras borrar y recuperar. |
| [`models/rewind_guardrail.py`](odoo_rewind/models/rewind_guardrail.py) | `RewindGuardrailRegistry` extensible + 15 guardrails ERP + Guardrail Universal + `execute_compensation()` (Notas de Crédito, Devoluciones con lotes `uom_id`, Unbuild, Reembolsos TPV y Nóminas). |
| [`models/rewind_engine.py`](odoo_rewind/models/rewind_engine.py) | Motor `rewind.restore.engine`: `plan_revert`, `dry_run_revert` (savepoint), `execute_revert`, `reconstruct_state_at`, `rewind_to_point_in_time`, `clone_version_as_draft`, `create_named_bookmark`, `revert_single_field` y `preview/execute_incident_recovery`. |
| [`models/rewind_sandbox.py`](odoo_rewind/models/rewind_sandbox.py) | Modelo `rewind.sandbox.session`: Modo Prueba en Vivo con caché por cursor multi-worker safe, `start_sandbox`, `action_keep_changes` y `action_discard_all`. |
| [`models/rewind_config_snapshot.py`](odoo_rewind/models/rewind_config_snapshot.py) | Modelo `rewind.config.snapshot`: Foto de Configuración / Safe Studio (revierte solo metadatos sin tocar pedidos ni facturas). |
| [`models/rewind_forensic.py`](odoo_rewind/models/rewind_forensic.py) | Servicio `rewind.forensic.service`: genera el Certificado Forense HTML/PDF imprimible sellado con doble SHA-256. |
| [`models/rewind_health.py`](odoo_rewind/models/rewind_health.py) | Servicio `rewind.health.service`: calcula el *Partner Recoverability Health Score* (0–100 %) y escanea modelos custom con cascadas SQL. |
| [`models/rewind_request.py`](odoo_rewind/models/rewind_request.py) | Modelo `rewind.restore.request`: flujo *Maker-Checker* (solicitud con Dry-Run adjunto + aprobación y ejecución por Admin). |
| [`models/rewind_alert.py`](odoo_rewind/models/rewind_alert.py) | Modelos `rewind.alert.rule` y `rewind.alert.event`: reglas de alerta ante borrados masivos, cambios de precio o intentos bloqueados por Guardrail. |
| [`models/rewind_ai.py`](odoo_rewind/models/rewind_ai.py) | Servicio `rewind.ai.service`: motor determinista *Ask the History* + registro de 4 acciones nativas IA/MCP (`use_in_ai=True`). |
| [`models/rewind_demo.py`](odoo_rewind/models/rewind_demo.py) | Servicio `rewind.demo.service`: los 7 escenarios reales en PostgreSQL del Interactive Demo Lab. |
| [`controllers/main.py`](odoo_rewind/controllers/main.py) | Todos los endpoints `/odoo_rewind/*` (JSON-RPC para Owl 3 + ruta HTTP del Certificado Forense). |
| [`security/rewind_security.xml`](odoo_rewind/security/rewind_security.xml) y [`security/ir.access.csv`](odoo_rewind/security/ir.access.csv) | Grupos de seguridad de Odoo 20 (`Viewer`, `Restorer`, `Admin`) y reglas globales multiempresa unificadas. |
| [`data/rewind_default_config.xml`](odoo_rewind/data/rewind_default_config.xml) y [`data/rewind_cron.xml`](odoo_rewind/data/rewind_cron.xml) | Reglas de alerta iniciales y trabajo programado diario de purga por retención (`keep_days`). |
| `wizard/*.py` (4 archivos) | Asistentes clásicos: `rewind_restore_wizard.py`, `rewind_compare_wizard.py`, `rewind_blame_wizard.py`, `rewind_ai_wizard.py`. |
| `views/*.xml` (9 archivos) | Vistas de árbol/formulario, acciones cliente y menús (`web_icon="odoo_rewind,static/description/icon.png"`). |
| `static/src/components/*` (15 archivos) + [`rewind.scss`](odoo_rewind/static/src/scss/rewind.scss) | 8 componentes Owl 3 (`proxy`, `signal`, `useProps`, `useListener`, guardas HOOT para no interferir con `WebSuite`). |
| `i18n/es.po` | Traducciones oficiales al español. |
| `tests/*.py` (3 archivos) | **43 tests automatizados** cubriendo Core, ERP real (Ventas, Facturas, Pagos, Albaranes con Lotes), Seguridad ACL/Multiempresa, Sandbox, AI Auto-Airbag, Health Score, Safe Studio, Forense y Guardrails universales. |

---

## 5. Motor Universal y Guardrails ERP (15 modelos + Guardrail Universal)

El motor de captura, papelera y restauración es **100 % universal** para cualquier modelo de Odoo. Encima de él, [`models/rewind_guardrail.py`](odoo_rewind/models/rewind_guardrail.py) protege **15 modelos críticos de Odoo 20 Enterprise** más un **Guardrail Universal automático**:

| Dominio | Modelos protegidos | Qué impide | Compensación legal 1-clic |
| :--- | :--- | :--- | :--- |
| **Contabilidad y Pagos** | `account.move`, `account.move.line`, `account.payment`, `account.bank.statement.line` | Revertir facturas `posted`/`paid` a borrador, borrar `posted_before`, alterar pagos activos o líneas bancarias conciliadas. | Nota de Crédito (`account_move_reversal`) · Cancelación de pago (`account_payment_cancel`) |
| **Almacén y Trazabilidad** | `stock.picking`, `stock.move`, `stock.scrap` | Reabrir albaranes `done` (doble descuento de stock / pérdida de lotes) o alterar desechos validados. | Devolución guiada conservando `lot_id` y `uom_id` (`stock_return_picking`) |
| **Ventas, Compras y Fabricación** | `sale.order`, `purchase.order`, `mrp.production`, `repair.order` | Cancelar pedidos con entregas/facturas cerradas o revertir órdenes de fabricación/reparación ya terminadas. | Flujo nativo de cancelación / Devolución / Orden de Desmontaje (`mrp_unbuild`) |
| **TPV, Nóminas, Gastos y Firma** | `pos.order`, `hr.payslip`, `hr.expense.sheet`, `sign.request` | Corromper tickets TPV cobrados, nóminas pagadas, gastos contabilizados o contratos firmados legalmente. | Reembolso TPV (`pos_order_refund`) · Rectificativa de Nómina (`hr_payslip_refund`) |
| **Universal (cualquier modelo)** | Cualquier modelo nativo, de terceros o custom `x_*` | Borrar o alterar registros sellados con `inalterable_hash` o `posted_before`, o modelos con política `block`. | Configurable por modelo (`strict` / `warn` / `block`) sin escribir código |

### Cómo registrar un Guardrail propio en 10 líneas (para Partners)

```python
from odoo.addons.odoo_rewind.models.rewind_guardrail import RewindGuardrailRegistry

@RewindGuardrailRegistry.register("x_mi_contrato")
def _guardrail_mi_contrato(env, record, operation, field_name, old_val, new_val):
    if record and record.exists() and record.state == "firmado":
        return {
            "level": "blocked",
            "code": "CUSTOM_CONTRACT_SIGNED",
            "message": env._("El contrato %s ya está firmado y no puede revertirse.", record.display_name),
            "compensation_type": False,
        }
    return None
```

---

## 6. Seguridad, Roles (`ir.access.csv`), Multiempresa y Cadena SHA-256

Odoo 20 unifica permisos de modelo y reglas de registro en [`security/ir.access.csv`](odoo_rewind/security/ir.access.csv):

| Grupo | Permisos |
| :--- | :--- |
| **Odoo Time Machine / Viewer** (`group_rewind_viewer`) | Consultar historial, Time Machine (`Alt+Z`), comparar versiones, descargar Certificado Forense y enviar solicitudes de aprobación (*Maker-Checker*). |
| **Odoo Time Machine / Restorer** (`group_rewind_restorer`) | Todo lo anterior + ejecutar restauraciones, recuperar de la Papelera y usar el *Modo Prueba en Vivo* (siempre sujeto a sus propios permisos sobre el modelo destino). |
| **Odoo Time Machine / Administrator** (`group_rewind_admin`) | Todo lo anterior + configurar modelos rastreados, aprobar solicitudes *Maker-Checker*, crear/restaurar *Fotos de Configuración*, gestionar reglas de alerta y verificar/reanclar la cadena SHA-256. |

- **Anti-escalada de privilegios:** el motor **nunca usa `sudo()`** para escribir, crear o borrar sobre el modelo de negocio destino. Si un usuario tiene `Odoo Time Machine / Restorer` pero no tiene permiso de escritura en Contabilidad o Nóminas, Odoo deniega la restauración y ofrece enviar una solicitud al responsable.
- **Aislamiento multiempresa:** todas las tablas operativas (`rewind.commit`, `rewind.change`, `rewind.trash.snapshot`, `rewind.alert.event`, `rewind.restore.request`, `rewind.sandbox.session`, `rewind.config.snapshot`) aplican regla global `['|', ('company_id', '=', False), ('company_id', 'in', company_ids)]`.
- **Cadena criptográfica SHA-256:** cada commit encadena su hash con el anterior (`prev_hash`). Cualquier alteración directa mediante SQL en PostgreSQL es detectada al instante por `verify_hash_chain()`.

---

## 7. Integración Nativa con Agentes IA y MCP de Odoo 20

1. **Zero-Config AI & MCP Auto-Airbag ([`rewind_ai_airbag.py`](odoo_rewind/models/rewind_ai_airbag.py)):**
   Cuando el módulo `ai` de Odoo 20 Enterprise está presente, Odoo Time Machine intercepta automáticamente `ir.actions.server._ai_tool_run`. Cada acción ejecutada por un Agente IA o cliente MCP queda envuelta en un commit etiquetado (`AI Airbag: <tool_name>`, `origin='ai_agent'`), lista para deshacerse en 1 clic desde *Bulk Undo & IA* o *Recuperación por Incidente*.

2. **4 Herramientas Nativas IA / MCP (`use_in_ai=True`, [`rewind_ai.py`](odoo_rewind/models/rewind_ai.py)):**
   Registradas automáticamente en `post_init_hook` con esquema JSON validado y ejecución bajo los permisos del usuario (`su=False`):
   - `rewind_ask_history` — Consulta en lenguaje natural quién cambió o borró qué.
   - `rewind_inspect_record_timeline` — Inspecciona la línea temporal unificada de un registro.
   - `rewind_dry_run_commit` — Ejecuta un simulador `SAVEPOINT` antes de tocar datos.
   - `rewind_safe_revert_commit` — Ejecuta una reversión supervisada respetando ACLs y Guardrails ERP.

---

## 8. Referencia Completa de Endpoints HTTP / JSON-RPC

Todos los endpoints están definidos en [`controllers/main.py`](odoo_rewind/controllers/main.py) con `auth="user"`:

| Ruta | Tipo | Función |
| :--- | :---: | :--- |
| `/odoo_rewind/recovery/home` | JSON-RPC | Carga inicial del Centro de Recuperación (cambios recientes, papelera, usuarios, sandbox). |
| `/odoo_rewind/recovery/preview` | JSON-RPC | Previsualiza recuperación por incidente (persona / origen / ventana temporal). |
| `/odoo_rewind/recovery/execute` | JSON-RPC | Ejecuta deshacer incidente omitiendo commits protegidos por Guardrail. |
| `/odoo_rewind/recovery/restore_all_trash` | JSON-RPC | Restaura en lote varios registros eliminados de la Papelera Relacional. |
| `/odoo_rewind/sandbox/status` · `start` · `keep` · `discard` | JSON-RPC | Control del Modo Prueba en Vivo (*What-If Sandbox*). |
| `/odoo_rewind/timeline` · `snapshot_at` · `point_in_time` | JSON-RPC | Time Machine, reconstrucción histórica y Dry-Run / restore. |
| `/odoo_rewind/field_histories` · `revert_single_field` | JSON-RPC | Inspector micro-campo sobre formularios y reversión de 1 solo campo. |
| `/odoo_rewind/bookmark` · `clone_draft` · `request_approval` | JSON-RPC | Puntos seguros con nombre, clonar versión como borrador y flujo *Maker-Checker*. |
| `/odoo_rewind/restore_trash` · `systray/feed` | JSON-RPC | Restauración de 1 registro desde Papelera / Toast y feed de Caja Negra. |
| `/odoo_rewind/health/report` · `health/protect` | JSON-RPC | Partner Recoverability Health Score y protección 1-clic de modelos descubiertos. |
| `/odoo_rewind/config_snapshot/status` · `create` · `restore` | JSON-RPC | Foto de Configuración / Safe Studio. |
| `/odoo_rewind/forensic/certificate/<model>/<res_id>` | HTTP | Genera y abre el Certificado Forense imprimible sellado con SHA-256. |
| `/odoo_rewind/demo/telemetry` · `demo/run` | JSON-RPC | Telemetría en vivo y ejecución de los 7 escenarios del Interactive Demo Lab. |

---

## 9. Instalación, Configuración y Suite de 43 Tests

### Requisitos
- **Odoo 20.0**, Community o Enterprise (Odoo.sh, Docker o servidor propio; no instalable en Odoo Online, que no admite módulos con código Python).
- Las herramientas del agente de IA necesitan el módulo `ai`, que solo está en **Enterprise**. El resto funciona igual en las dos ediciones.
- **PostgreSQL 15–17**, **Python 3.12+**.
- Sin dependencias Python externas: usa únicamente la librería estándar + el núcleo de Odoo 20 (`base`, `mail`, `web`).

### Instalación rápida
1. Copia la carpeta [`odoo_rewind/`](odoo_rewind/) en tu directorio `extra-addons` (o repositorio de Odoo.sh).
2. Actualiza la lista de aplicaciones en Odoo e instala **Odoo Time Machine — Safe Restore & AI Airbag** (o por CLI: `-i odoo_rewind`).
3. Al instalar, `post_init_hook` activa automáticamente los modelos ERP instalados, vincula los menús `Action ⚙️`, activa el cron diario de retención (`keep_days`) y registra las herramientas IA/MCP si el módulo `ai` está instalado.

### Ejecutar la suite completa de 43 tests automatizados (Docker / Windows)

```powershell
powershell -ExecutionPolicy Bypass -File .\run_tests.ps1 -KeepDb -Update
```

La suite ejecuta las 3 baterías de prueba sobre Odoo 20:
- [`tests/test_rewind_core.py`](odoo_rewind/tests/test_rewind_core.py) — Commits, compresión de deltas, cadena SHA-256, papelera relacional, continuidad de identidad y conflictos.
- [`tests/test_rewind_erp.py`](odoo_rewind/tests/test_rewind_erp.py) — Pedidos de venta con líneas `ON DELETE CASCADE`, facturas publicadas (`posted_before`), albaranes validados y compensaciones.
- [`tests/test_rewind_phase2.py`](odoo_rewind/tests/test_rewind_phase2.py) — Anti-escalada ACL, aislamiento multiempresa, reparación de referencias entrantes, rendimiento batch 10k+, pagos conciliados, devoluciones con lotes, 7 escenarios del Demo Lab, clonar como borrador, *Maker-Checker*, Modo Prueba en Vivo, recuperación por incidente, AI Auto-Airbag, Health Score, Foto de Configuración, Certificado Forense y los 15+ Guardrails universales.

---

<p align="center">
  <strong>Odoo Time Machine (v20.0.1.0.0)</strong> · Verificado con <strong>43 / 43 tests en verde</strong> sobre Odoo 20 Community y Enterprise.
</p>
