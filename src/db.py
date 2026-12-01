import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUTS_DIR = os.path.join(PROJECT_ROOT, "outputs")
EXPEDIENTES_JSON_FILE = os.path.join(OUTPUTS_DIR, "expedientes.json")
EXPEDIENTES_DB_FILE = os.path.join(OUTPUTS_DIR, "expedientes.db")

os.makedirs(OUTPUTS_DIR, exist_ok=True)


@contextmanager
def get_connection(db_path: str = EXPEDIENTES_DB_FILE):
    """Context manager for SQLite connections with WAL mode and Row factory."""
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str = EXPEDIENTES_DB_FILE, json_legacy_path: str = EXPEDIENTES_JSON_FILE) -> None:
    """Initializes the SQLite schema and migrates legacy JSON records if DB is empty."""
    with get_connection(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS expedientes (
                expediente_id TEXT PRIMARY KEY,
                fecha_creacion TEXT NOT NULL,
                actividad TEXT NOT NULL,
                superficie_m2 REAL NOT NULL,
                municipio TEXT DEFAULT '',
                dictamen_preliminar TEXT NOT NULL,
                presupuesto_total_eur REAL NOT NULL,
                presupuesto_obra_eur REAL DEFAULT 0.0,
                desglose_json TEXT DEFAULT '{}',
                riesgos_detectados TEXT NOT NULL,
                estado TEXT NOT NULL DEFAULT 'PENDIENTE_REVISION_INGENIERO',
                revisado_por TEXT,
                fecha_revision TEXT,
                notas_ingeniero TEXT
            )
            """
        )

        # Ensure columns exist on older DBs if schema evolves
        existing_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(expedientes)").fetchall()
        }
        migrations = {
            "municipio": "TEXT DEFAULT ''",
            "presupuesto_obra_eur": "REAL DEFAULT 0.0",
            "desglose_json": "TEXT DEFAULT '{}'",
        }
        for col, col_def in migrations.items():
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE expedientes ADD COLUMN {col} {col_def}")

        count = conn.execute("SELECT COUNT(*) AS c FROM expedientes").fetchone()["c"]
        if count == 0 and json_legacy_path and os.path.exists(json_legacy_path):
            try:
                with open(json_legacy_path, "r", encoding="utf-8") as f:
                    legacy_data = json.load(f)
                if isinstance(legacy_data, list):
                    for item in legacy_data:
                        if isinstance(item, dict) and item.get("expediente_id"):
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO expedientes (
                                    expediente_id, fecha_creacion, actividad, superficie_m2,
                                    municipio, dictamen_preliminar, presupuesto_total_eur,
                                    riesgos_detectados, estado, revisado_por, fecha_revision, notas_ingeniero
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    item["expediente_id"],
                                    item.get("fecha_creacion", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                                    item.get("actividad", "Desconocida"),
                                    float(item.get("superficie_m2", 0.0)),
                                    item.get("municipio", ""),
                                    str(item.get("dictamen_preliminar", "VIABLE_CON_OBRAS")).upper(),
                                    float(item.get("presupuesto_total_eur", 0.0)),
                                    item.get("riesgos_detectados", ""),
                                    str(item.get("estado", "PENDIENTE_REVISION_INGENIERO")).upper(),
                                    item.get("revisado_por"),
                                    item.get("fecha_revision"),
                                    item.get("notas_ingeniero"),
                                ),
                            )
            except (json.JSONDecodeError, OSError):
                pass


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    raw_desglose = data.pop("desglose_json", None)
    if raw_desglose:
        try:
            parsed = json.loads(raw_desglose)
            if parsed:
                data["desglose_presupuesto"] = parsed
        except json.JSONDecodeError:
            pass
    return data


def insert_expediente(
    expediente_id: str,
    actividad: str,
    superficie_m2: float,
    dictamen_preliminar: str,
    presupuesto_total_eur: float,
    riesgos_detectados: str,
    municipio: str = "",
    presupuesto_obra_eur: float = 0.0,
    desglose_presupuesto: dict[str, Any] | None = None,
    db_path: str = EXPEDIENTES_DB_FILE,
) -> dict[str, Any]:
    """Inserts a new expediente into SQLite and returns the stored record."""
    init_db(db_path=db_path)
    fecha_creacion = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    desglose_str = json.dumps(desglose_presupuesto or {}, ensure_ascii=False)

    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO expedientes (
                expediente_id, fecha_creacion, actividad, superficie_m2,
                municipio, dictamen_preliminar, presupuesto_total_eur,
                presupuesto_obra_eur, desglose_json, riesgos_detectados, estado
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                expediente_id,
                fecha_creacion,
                actividad,
                round(float(superficie_m2), 2),
                municipio.strip(),
                dictamen_preliminar.strip().upper(),
                round(float(presupuesto_total_eur), 2),
                round(float(presupuesto_obra_eur), 2),
                desglose_str,
                riesgos_detectados.strip(),
                "PENDIENTE_REVISION_INGENIERO",
            ),
        )
        row = conn.execute(
            "SELECT * FROM expedientes WHERE expediente_id = ?", (expediente_id,)
        ).fetchone()
    return _row_to_dict(row)


def get_expediente(expediente_id: str, db_path: str = EXPEDIENTES_DB_FILE) -> dict[str, Any] | None:
    """Fetches a single expediente by ID (case-insensitive)."""
    init_db(db_path=db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM expedientes WHERE UPPER(expediente_id) = UPPER(?)",
            (expediente_id.strip(),),
        ).fetchone()
    return _row_to_dict(row) if row else None


def list_expedientes(estado: str = "", db_path: str = EXPEDIENTES_DB_FILE) -> list[dict[str, Any]]:
    """Lists all expedientes ordered newest first, optionally filtered by estado."""
    init_db(db_path=db_path)
    with get_connection(db_path) as conn:
        if estado.strip():
            rows = conn.execute(
                "SELECT * FROM expedientes WHERE UPPER(estado) = UPPER(?) ORDER BY fecha_creacion DESC",
                (estado.strip(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM expedientes ORDER BY fecha_creacion DESC"
            ).fetchall()
    return [_row_to_dict(r) for r in rows]


def update_expediente(
    expediente_id: str,
    nuevo_estado: str = "",
    ingeniero_revisor: str = "",
    notas_validacion: str = "",
    db_path: str = EXPEDIENTES_DB_FILE,
) -> dict[str, Any] | None:
    """Updates an existing expediente after human review and returns the updated record."""
    init_db(db_path=db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM expedientes WHERE UPPER(expediente_id) = UPPER(?)",
            (expediente_id.strip(),),
        ).fetchone()
        if not row:
            return None

        updates = []
        params: list[Any] = []
        if nuevo_estado.strip():
            updates.append("estado = ?")
            params.append(nuevo_estado.strip().upper())
            updates.append("fecha_revision = ?")
            params.append(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        if ingeniero_revisor.strip():
            updates.append("revisado_por = ?")
            params.append(ingeniero_revisor.strip())
        if notas_validacion.strip():
            updates.append("notas_ingeniero = ?")
            params.append(notas_validacion.strip())

        if updates:
            params.append(row["expediente_id"])
            conn.execute(
                f"UPDATE expedientes SET {', '.join(updates)} WHERE expediente_id = ?",
                params,
            )

        updated = conn.execute(
            "SELECT * FROM expedientes WHERE expediente_id = ?", (row["expediente_id"],)
        ).fetchone()
    return _row_to_dict(updated)
