import gc
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from chromadb import Documents, EmbeddingFunction, Embeddings
from pydantic import ValidationError

from src.agent import extract_text_content
from src.classifier import should_block_out_of_domain
from src.db import get_expediente, init_db, insert_expediente, list_expedientes, update_expediente
from src.rag import NormativaRAG
from src.tools import (
    actualizar_estado_informe,
    calcular_presupuesto_obra,
    calcular_presupuesto_tecnico,
    calcular_rampa_accesible,
    consultar_expediente,
    extraer_datos_url_local,
    generar_borrador_email_cliente,
    generar_borrador_informe,
    registrar_expediente,
    validate_public_url,
)


class _DummyEmbeddingFunction(EmbeddingFunction):
    """Embedding determinista ligero para pruebas unitarias offline de ChromaDB."""

    def __init__(self):
        pass

    @staticmethod
    def name() -> str:
        return "dummy_test_embedding"

    def __call__(self, input: Documents) -> Embeddings:
        vectors = []
        for text in input:
            lowered = text.lower()
            vectors.append([
                float(lowered.count("altura") + lowered.count("2,50")),
                float(lowered.count("rampa") + lowered.count("sua") + lowered.count("escalon")),
                float(lowered.count("acustico") + lowered.count("db-hr") + lowered.count("dba")),
                float(len(lowered) % 17 + 1),
            ])
        return vectors


class TestSQLiteCRM(unittest.TestCase):
    def test_legacy_migration_and_crud(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "expedientes.db")
            json_path = os.path.join(tmpdir, "expedientes.json")
            with open(json_path, "w", encoding="utf-8") as f:
                json.dump(
                    [
                        {
                            "expediente_id": "EXP-2026-AAAAAA",
                            "fecha_creacion": "2026-11-17 10:00:00",
                            "actividad": "Tienda de ropa",
                            "superficie_m2": 75.0,
                            "dictamen_preliminar": "VIABLE",
                            "presupuesto_total_eur": 966.5,
                            "riesgos_detectados": "Ninguno",
                            "estado": "PENDIENTE_REVISION_INGENIERO",
                        }
                    ],
                    f,
                )

            init_db(db_path=db_path, json_legacy_path=json_path)
            migrated = get_expediente("EXP-2026-AAAAAA", db_path=db_path)
            self.assertIsNotNone(migrated)
            self.assertEqual(migrated["actividad"], "Tienda de ropa")

            insert_expediente(
                expediente_id="EXP-2026-BBBBBB",
                actividad="Cafetería",
                superficie_m2=85.0,
                dictamen_preliminar="INVIABLE_CRITICO",
                presupuesto_total_eur=2477.0,
                riesgos_detectados="Sin salida de humos",
                municipio="Sevilla",
                presupuesto_obra_eur=380.0,
                db_path=db_path,
            )

            all_exps = list_expedientes(db_path=db_path)
            self.assertEqual(len(all_exps), 2)

            updated = update_expediente(
                expediente_id="EXP-2026-BBBBBB",
                nuevo_estado="APROBADO_INGENIERO",
                ingeniero_revisor="Col. 1234",
                notas_validacion="Validado en visita",
                db_path=db_path,
            )
            self.assertEqual(updated["estado"], "APROBADO_INGENIERO")
            self.assertEqual(updated["revisado_por"], "Col. 1234")


class TestNormativaRAG(unittest.TestCase):
    def test_cosine_space_intro_chunk_and_hash_reindex(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            data_dir = os.path.join(tmpdir, "data")
            chroma_dir = os.path.join(tmpdir, "chroma")
            os.makedirs(data_dir)

            md_path = os.path.join(data_dir, "01_test.md")
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(
                    "# Ordenanza Test\n"
                    "Texto introductorio general sobre locales comerciales en planta baja.\n\n"
                    "## 1. Alturas\n"
                    "Altura libre mínima de 2,50 metros en zona comercial.\n"
                )

            rag = NormativaRAG(
                data_dir=data_dir,
                chroma_dir=chroma_dir,
                collection_name="test_col",
                embedding_fn=_DummyEmbeddingFunction(),
            )
            self.assertEqual(rag.collection.metadata.get("hnsw:space"), "cosine")
            self.assertEqual(rag.collection.count(), 2)
            self.assertFalse(rag.sync_index())

            # Modificar archivo debe disparar reindexación automática
            with open(md_path, "a", encoding="utf-8") as f:
                f.write("\n## 2. Rampa DB-SUA 9\nPendiente máxima del 10% en tramos cortos.\n")

            self.assertTrue(rag.sync_index())
            self.assertEqual(rag.collection.count(), 3)

            res = rag.search("altura mínima 2,50", n_results=2)
            self.assertIn("01_test.md", res)
            self.assertNotIn("relevancia: -", res)
            del rag
            gc.collect()


class TestToolsAndValidation(unittest.TestCase):
    def test_presupuesto_tecnico_determinista(self):
        res_inocua = json.loads(
            calcular_presupuesto_tecnico.invoke({
                "superficie_m2": 75,
                "tipo_actividad": "inocua",
                "requiere_estudio_acustico": False,
                "requiere_proyecto_electrico": False,
            })
        )
        # 650 * 1.21 + 180 = 786.5 + 180 = 966.5
        self.assertEqual(res_inocua["presupuesto_total_estimado_eur"], 966.5)

        res_cal = json.loads(
            calcular_presupuesto_tecnico.invoke({
                "superficie_m2": 85,
                "tipo_actividad": "calificada",
                "requiere_estudio_acustico": True,
                "requiere_proyecto_electrico": False,
            })
        )
        # (1250 + 450) * 1.21 + 420 = 2057 + 420 = 2477.0
        self.assertEqual(res_cal["presupuesto_total_estimado_eur"], 2477.0)

    def test_presupuesto_obra_determinista(self):
        res_pem = json.loads(
            calcular_presupuesto_obra.invoke({
                "longitud_rampa_m": 1.2,
                "reforma_aseo_pmr": True,
                "incluir_extraccion_humos": True,
                "incluir_kit_incendios": True,
            })
        )
        # max(600, 540) + 2800 + 4200 + 380 = 7980.0
        self.assertEqual(res_pem["pem_total_estimado_sin_iva_eur"], 7980.0)

    def test_rampa_accesible_cte(self):
        r12 = json.loads(calcular_rampa_accesible.invoke({"altura_escalon_cm": 12}))
        self.assertEqual(r12["pendiente_maxima_cte"], "10%")
        self.assertEqual(r12["longitud_rampa_metros"], 1.2)

        r60 = json.loads(calcular_rampa_accesible.invoke({"altura_escalon_cm": 60}))
        self.assertEqual(r60["pendiente_maxima_cte"], "6%")
        self.assertIn("advertencia_cte", r60)

    def test_ssrf_protection(self):
        for bad_url in [
            "file:///etc/passwd",
            "http://localhost:8000/admin",
            "http://127.0.0.1:8080",
            "http://169.254.169.254/latest/meta-data/",
            "http://192.168.1.1/",
        ]:
            with self.assertRaises(ValueError):
                validate_public_url(bad_url)

    def test_scraping_blocks_redirect_to_private_host(self):
        fake_response = Mock()
        fake_response.status_code = 302
        fake_response.headers = {"location": "http://127.0.0.1/"}
        with patch("src.tools.requests.get", return_value=fake_response) as mock_get:
            resultado = extraer_datos_url_local.invoke({"url": "http://93.184.216.34/"})
        self.assertTrue(resultado.startswith("URL_INVALIDA:"))
        self.assertEqual(mock_get.call_count, 1)

    def test_email_and_report_reject_invalid_ids(self):
        msg_email = generar_borrador_email_cliente.invoke({
            "expediente_id": "PENDIENTE_REVISION_INGENIERO",
            "nombre_cliente": "Carlos",
            "resumen_conclusiones": "Resumen de prueba suficientemente largo.",
        })
        self.assertTrue(msg_email.startswith("ERROR:"))

        msg_inf = generar_borrador_informe.invoke({
            "expediente_id": "NO_EXISTE",
            "actividad": "Bar",
            "superficie_m2": 80,
            "dictamen_preliminar": "VIABLE",
            "analisis_normativo_detallado": "Detalle normativo de prueba completo.",
            "desglose_economico": "Total: 966,50 €",
            "puntos_revision_ingeniero": "Revisar altura libre en visita.",
        })
        self.assertTrue(msg_inf.startswith("ERROR:"))

    def test_registrar_expediente_rejects_zero_budget(self):
        with self.assertRaises(ValidationError):
            registrar_expediente.invoke({
                "actividad": "Clínica Dental",
                "superficie_m2": 80,
                "dictamen_preliminar": "VIABLE_CON_OBRAS",
                "presupuesto_total_eur": 0.0,
                "riesgos_detectados": "Accesibilidad",
            })

    def test_informe_revisado_no_se_sobrescribe(self):
        with patch("src.tools.get_expediente", return_value={"estado": "APROBADO_INGENIERO"}):
            resultado = generar_borrador_informe.invoke({
                "expediente_id": "EXP-2026-AAAAAA", "actividad": "Tienda",
                "superficie_m2": 75, "dictamen_preliminar": "VIABLE",
                "analisis_normativo_detallado": "Texto de prueba",
                "desglose_economico": "966,50 EUR",
                "puntos_revision_ingeniero": "Revisar acceso",
            })
            self.assertIn("BLOQUEO HITL", resultado)

    def test_chat_solo_puede_consultar(self):
        ref = "EXP-2026-AAAAAA"
        with patch("src.tools.get_expediente", return_value={"estado": "PENDIENTE_REVISION_INGENIERO"}):
            self.assertIn("PENDIENTE", consultar_expediente.invoke({"expediente_id": ref}))
            for estado in ("APROBADO_INGENIERO", "RECHAZADO_INVIABLE", "EN_SUBSANACION"):
                with self.assertRaises(ValidationError):
                    consultar_expediente.invoke({
                        "expediente_id": ref, "nuevo_estado": estado, "ingeniero_revisor": "Laura"
                    })
            self.assertIn("BLOQUEO HITL", generar_borrador_email_cliente.invoke({
                "expediente_id": ref, "nombre_cliente": "Ana", "resumen_conclusiones": "Resumen de prueba"
            }))

    def test_actualizar_estado_informe_refleja_revision(self):
        import src.tools as tools_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            ruta = os.path.join(tmpdir, "Borrador_EXP-2026-AAAAAA.md")
            with open(ruta, "w", encoding="utf-8") as f:
                f.write(
                    "# INFORME\n"
                    "**Estado del documento:** ⚠️ BORRADOR PRELIMINAR\n\n"
                    "Contenido técnico.\n"
                )

            with patch.object(tools_mod, "INFORMES_DIR", tmpdir):
                ruta_actualizada = actualizar_estado_informe(
                    expediente_id="EXP-2026-AAAAAA",
                    estado="APROBADO_INGENIERO",
                    ingeniero_revisor="Laura Gómez - Col. 4821",
                    notas_validacion="Validado en visita técnica.",
                )

            self.assertEqual(ruta_actualizada, ruta)
            with open(ruta, "r", encoding="utf-8") as f:
                contenido = f.read()
            self.assertIn("APROBADO POR INGENIERO COLEGIADO", contenido)
            self.assertIn("Laura Gómez - Col. 4821", contenido)
            self.assertIn("Validado en visita técnica.", contenido)
            self.assertNotIn("BORRADOR PRELIMINAR", contenido)

    def test_registrar_expediente_creates_provisional_report(self):
        import src.tools as tools_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "expedientes.db")
            informes_dir = os.path.join(tmpdir, "informes")
            os.makedirs(informes_dir)

            def _fake_insert(**kwargs):
                return insert_expediente(**kwargs, db_path=db_path)

            with patch.object(tools_mod, "INFORMES_DIR", informes_dir), patch.object(
                tools_mod, "insert_expediente", side_effect=_fake_insert
            ):
                res = registrar_expediente.invoke({
                    "actividad": "Tienda de ropa",
                    "superficie_m2": 75.0,
                    "dictamen_preliminar": "VIABLE",
                    "presupuesto_total_eur": 966.5,
                    "riesgos_detectados": "Cumple altura libre y aseo.",
                    "desglose_json": json.dumps({
                        "honorarios_ingenieria_sin_iva": 650.0,
                        "presupuesto_total_estimado_eur": 966.5,
                    }),
                })
                self.assertIn("SIGUIENTE PASO OBLIGATORIO", res)
                expediente_id = res.split("ID: ", 1)[1].split(" ", 1)[0]
                guardado = get_expediente(expediente_id, db_path=db_path)
                self.assertEqual(
                    guardado["desglose_presupuesto"]["presupuesto_total_estimado_eur"],
                    966.5,
                )
                files = os.listdir(informes_dir)
                self.assertEqual(len(files), 1)
                self.assertTrue(files[0].startswith("Borrador_EXP-"))
                with open(os.path.join(informes_dir, files[0]), "r", encoding="utf-8") as f:
                    content = f.read()
                self.assertIn("Tienda de ropa", content)
                self.assertIn("966.50 €", content)


class TestClassifierAndAgentIsolation(unittest.TestCase):
    @patch.dict(os.environ, {"ADECUATECH_CLASSIFIER": "shared"})
    def test_clasificador_reutiliza_modelo_del_rag(self):
        from src.classifier import IntentDecisionModel
        from src.rag import get_embedding_function

        with patch("src.rag._embedding_fn", None), patch(
            "src.rag.embedding_functions.SentenceTransformerEmbeddingFunction"
        ) as constructor:
            constructor.return_value.side_effect = [
                [[1, 0, 0]], [[0, 1, 0]], [[0, 0, 1]], [[0, 1, 0]]
            ]
            model = IntentDecisionModel()
            self.assertIs(model.embed, get_embedding_function())
            constructor.assert_called_once()
            result = model.predict("Consulta sobre aislamiento")
            self.assertEqual(result["intent"], "CONSULTA_NORMATIVA")
            self.assertAlmostEqual(sum(result["probabilities"].values()), 1, places=3)

    def test_context_routing_does_not_block_followups(self):
        decision_low = {"intent": "FUERA_DE_DOMINIO", "confidence": 0.65}
        # Sin historial y sin palabras clave -> sí bloquea
        self.assertTrue(
            should_block_out_of_domain(decision_low, "¿Cómo se hace un gazpacho?", history=[])
        )
        # Con historial técnico activo -> NO bloquea seguimiento corto con confianza 0.65
        self.assertFalse(
            should_block_out_of_domain(
                decision_low,
                "Sí, perfecto, procede",
                history=[{"role": "user", "content": "Analiza este local de 80 m²"}],
            )
        )
        # Con palabra clave de dominio aunque no haya historial -> NO bloquea
        self.assertFalse(
            should_block_out_of_domain(decision_low, "Aprueba el EXP-2026-52CFEA", history=[])
        )

    def test_agent_backend_isolated_to_skills(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-test-dummy"}):
            from src.agent import build_agent

            agent = build_agent()
            self.assertIsNotNone(agent)

    def test_skill_frontmatter_names_match_directories(self):
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        skills_root = os.path.join(project_root, "skills")
        for directory in sorted(os.listdir(skills_root)):
            skill_path = os.path.join(skills_root, directory, "SKILL.md")
            if not os.path.isfile(skill_path):
                continue
            with open(skill_path, "r", encoding="utf-8") as f:
                contenido = f.read()
            nombre = ""
            for line in contenido.splitlines():
                if line.startswith("name:"):
                    nombre = line.split(":", 1)[1].strip()
                    break
            self.assertEqual(
                nombre,
                directory,
                f"El name '{nombre}' de {skill_path} debe coincidir con el directorio '{directory}'.",
            )

    def test_extract_text_content_unwraps_gradio_and_serialized_blocks(self):
        # Lista de bloques de Gradio 6 / LangChain
        blocks = [{"text": "Desglose de costos", "type": "text"}]
        self.assertEqual(extract_text_content(blocks), "Desglose de costos")

        # String serializado imitado por el LLM
        serialized = "[{'text': 'Total: 5.277 €', 'type': 'text'}]"
        self.assertEqual(extract_text_content(serialized), "Total: 5.277 €")

        # Texto normal
        self.assertEqual(extract_text_content("Hola mundo"), "Hola mundo")


if __name__ == "__main__":
    unittest.main()
