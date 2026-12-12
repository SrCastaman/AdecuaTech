# AdecúaTech Ingeniería S.L. — Copiloto de Viabilidad y Licencias

Asistente agéntico para estudios previos de viabilidad normativa (Código Técnico de la Edificación -CTE- y ordenanzas municipales), cálculo determinista de presupuestos de licencia y obra de adaptación (PEM), captación de locales desde URL y gestión de expedientes con validación **Human-in-the-Loop**.

> **Aviso:** los documentos generados son borradores preliminares. No sustituyen la revisión, firma ni responsabilidad de un ingeniero colegiado.

## Arquitectura

1. **Modelo de Decisión (Triaje NLI)** (`src/classifier.py`): `MoritzLaurer/mDeBERTa-v3-base-mnli-xnli` en CPU para enrutar entre `ESTUDIO_VIABILIDAD`, `CONSULTA_NORMATIVA` y `FUERA_DE_DOMINIO`, con umbral sensible al contexto conversacional.
2. **RAG Híbrido** (`src/rag.py`): `ChromaDB` con distancia coseno (`hnsw:space: cosine`), embeddings multilingües (`paraphrase-multilingual-MiniLM-L12-v2`), sincronización automática por hash SHA-256 sobre `data/normativa/*.md` y re-ranking léxico-semántico.
3. **Núcleo Agéntico y Harness** (`src/agent.py`): `DeepAgents` (`create_deep_agent`) conectado a OpenRouter, con `CompositeBackend` aislado (`StateBackend` efímero por defecto y acceso en disco restringido a `/skills/`).
4. **Herramientas Deterministas y CRM SQLite** (`src/tools.py`, `src/db.py`):
   - `extraer_datos_url_local`: protección SSRF, descarga con `curl_cffi`, seguimiento manual de redirecciones y fallback JS con `patchright`.
   - `calcular_presupuesto_tecnico` y `calcular_presupuesto_obra`: cálculo exacto sin depender del LLM.
   - `calcular_rampa_accesible`: geometría reglamentaria CTE DB-SUA 9 (10% / 8% / 6% y avisos > 55 cm).
   - Persistencia concurrente en SQLite (`outputs/expedientes.db`) con migración automática desde `outputs/expedientes.json`.
5. **Interfaz Gradio + Observabilidad** (`app.py`): sesiones aisladas por `gr.State`, visor de informes, emails, CRM SQLite y panel directo de resolución para el ingeniero colegiado, con trazas en Langfuse.

> Diagrama de arquitectura actual (también disponible como imagen en `diagrama.png`):

```mermaid
flowchart TB
    U["Usuario<br/>técnico junior / cliente"] --> G["Interfaz Gradio<br/>sesiones gr.State · auth opcional"]
    G --> C{"Modelo de decisión zero-shot<br/>mDeBERTa NLI (CPU)"}
    C -->|Fuera de dominio| R["Respuesta corta<br/>de cortesía"]
    C -->|Viabilidad / normativa| A

    subgraph CORE["Núcleo agéntico"]
        direction TB
        A["Agente DeepAgents + OpenRouter<br/>timeout 120 s · 2 reintentos"]
        S["Skills /skills/<br/>4 protocolos operativos"]
        A --> S
    end

    subgraph G1["Consulta normativa"]
        T1["buscar_normativa_y_tarifas"]
    end

    subgraph G2["Cálculo determinista"]
        direction TB
        T2["calcular_presupuesto_tecnico"]
        T3["calcular_presupuesto_obra"]
        T4["calcular_rampa_accesible"]
    end

    subgraph G3["Gestión de expedientes"]
        direction TB
        T5["registrar_expediente"]
        T6["generar_borrador_informe"]
        T7["consultar_o_actualizar_expediente"]
        T8["generar_borrador_email_cliente"]
    end

    subgraph G4["Captación de locales"]
        T9["extraer_datos_url_local<br/>SSRF · redirects · patchright"]
    end

    A --> G1 & G2 & G3 & G4

    T1 --> CH[("ChromaDB<br/>normativa indexada")]
    T5 --> DB[("SQLite CRM<br/>outputs/expedientes.db")]
    T7 --> DB
    T6 --> MD["Informes Markdown<br/>outputs/informes/"]
    T8 --> EM["Emails Markdown<br/>outputs/emails/"]
    T9 --> WEB["Portales inmobiliarios<br/>web pública"]

    A -. trazas .-> LF["Langfuse"]

    MD --> H["Revisión humana<br/>ingeniero colegiado"]
    DB --> H
    H -->|"HITL · ingeniero_revisor obligatorio"| DB
    H -->|"actualiza estado"| MD

    classDef ui fill:#e8f0fe,stroke:#1a73e8,stroke-width:2px,color:#0b1f3a
    classDef agent fill:#e6f4ea,stroke:#137333,stroke-width:2px,color:#0b2e13
    classDef tool fill:#fff4e5,stroke:#b06000,stroke-width:2px,color:#3d2600
    classDef store fill:#f3e8fd,stroke:#7b1fa2,stroke-width:2px,color:#2e0a3d
    classDef human fill:#fce8e6,stroke:#c5221f,stroke-width:2px,color:#3d0b09
    classDef external fill:#eceff1,stroke:#546e7a,stroke-width:2px,color:#1c313a
    classDef group fill:#fafafa,stroke:#9e9e9e,stroke-width:1px,color:#333333

    class U,G ui
    class C,A,S agent
    class T1,T2,T3,T4,T5,T6,T7,T8,T9 tool
    class CH,DB,MD,EM,LF store
    class R,H human
    class WEB external
    class G1,G2,G3,G4,CORE group
```

## Requisitos e instalación

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
patchright install chromium
```

La primera ejecución descarga los modelos de clasificación y embeddings, por lo que puede tardar varios minutos.

## Configuración (`.env`)

Crea un archivo `.env` en la raíz del proyecto:

```env
OPENROUTER_API_KEY=sk-or-...
OPENROUTER_MODEL=openai/gpt-4o-mini

# Opcional: observabilidad con Langfuse
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_BASE_URL=https://cloud.langfuse.com

# Opcional: autenticación de la interfaz Gradio
GRADIO_AUTH_USER=usuario
GRADIO_AUTH_PASSWORD=contraseña

# Opcional: red
GRADIO_SERVER_NAME=127.0.0.1
GRADIO_SERVER_PORT=7860
```

> Si se configura `GRADIO_SERVER_NAME` con una interfaz distinta de `127.0.0.1` o `localhost`, la aplicación exige `GRADIO_AUTH_USER` y `GRADIO_AUTH_PASSWORD` para evitar exponer el CRM y los informes sin autenticación.

## Despliegue y Ejecución (Gradio)

1. Crea y activa el entorno virtual e instala las dependencias:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

2. Configura tu archivo `.env` en la raíz del proyecto (puedes partir de `.env.example`).
3. Arranca la aplicación:

```bash
python app.py
```

El servidor levanta la interfaz en `http://127.0.0.1:7860` y genera automáticamente un enlace público temporal (`*.gradio.live`) mediante `share=True`.

- **Vídeo de demostración:** [PENDIENTE: enlace al vídeo de demostración]

## Tests

```bash
python -m unittest discover -s tests -v
```

## Flujo Human-in-the-Loop

1. El agente analiza el local y registra el expediente en estado `PENDIENTE_REVISION_INGENIERO`.
2. Genera un borrador de informe en `outputs/informes/Borrador_EXP-YYYY-XXXXXX.md`.
3. El ingeniero colegiado revisa el expediente en la pestaña **Validación Ingeniero**.
4. Al guardar la resolución, SQLite cambia de estado y el borrador Markdown refleja el revisor, la fecha y las notas.
5. El email al cliente solo debe enviarse después de la aprobación humana.

## Trazas de Observabilidad (Langfuse)

| Caso de prueba | Descripción | Enlace público |
| :--- | :--- | :--- |
| 1. Captación web + Viabilidad | Análisis de local para cafetería desde URL | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/9be34748f24a1cc7f770f274b6f2ad56?observation=b95b3a637b6aba84) |
| 2. Local > 100 m² + Obra | Gimnasio de 240 m² (accesibilidad, obra y verificación *in situ*) | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/1bf4ccf0950af35dc6a6fd48d4a38822?observation=aaf3426f7f802a07) |
| 3. Consulta normativa (RAG) | Aislamiento acústico y requisitos del CTE | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/e717a4f6c64b94b816e165b25dde620e?observation=abe2cb91b9c438f6) |
| 4. Fuera de dominio | Pregunta de gazpacho (filtrado temprano / rechazo) | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/fff6ca80290ca6ae64224bdf0ab8ed7d?observation=e685d121d9aa51e7) |
| 5. Comunicación HITL | Redacción de correo tras aprobación del ingeniero | [Ver traza](https://cloud.langfuse.com/project/cmwkoozuy002wad0k39jh9yeo/traces/c4a2b196f25689bd8cee65f558b04b5e?observation=b740729d0aaaaa3a) |

## Estructura

```text
app.py                  Interfaz Gradio y panel HITL
src/agent.py            Agente DeepAgents, prompt y pipeline
src/classifier.py       Triaje zero-shot
src/rag.py              Indexación y búsqueda en ChromaDB
src/tools.py            Herramientas deterministas y documentos
src/db.py               CRM SQLite, migración y CRUD
skills/                 4 protocolos operativos del agente
data/normativa/         5 documentos de conocimiento
tests/                  Tests unitarios
outputs/                Informes, emails y base de datos local
chroma_db/              Índice vectorial persistente
```

## Limitaciones conocidas

- La base normativa incluida es genérica y de apoyo; no sustituye la normativa oficial de cada municipio.
- El scraping puede fallar en portales con anti-bot; en ese caso hay que pegar el texto del anuncio.
- El CRM y los informes son compartidos por los usuarios autenticados de la instalación; no es un sistema multi-tenant.
- El agente no firma ni aprueba licencias: solo prepara borradores para revisión humana.
