import sys, tempfile, unittest
from datetime import date
from pathlib import Path
RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src")); sys.path.insert(0, str(RAIZ / "simulacao"))
from comercial import carga
from comercial.diarizacao import meta_diaria, pesos_do_mes, pesos_por_dia_semana, ritmo
from comercial.regras import atingimento, medalha, pontuacao, pontos_por_faixa, projecao_fechamento

FAIXAS = {"RECEITA_META": [(0.9, 10), (1.0, 20)], "SERVICOS": [(0.85, 6), (1.0, 10)]}

class TestRegras(unittest.TestCase):
    def test_faixa_maior_atingida(self):
        self.assertEqual(pontos_por_faixa(FAIXAS["RECEITA_META"], 0.95), 10)
        self.assertEqual(pontos_por_faixa(FAIXAS["RECEITA_META"], 1.02), 20)
        self.assertEqual(pontos_por_faixa(FAIXAS["RECEITA_META"], 0.50), 0)
        self.assertIsNone(pontos_por_faixa(FAIXAS["RECEITA_META"], None))
    def test_loja_sem_servico_fora_do_maximo(self):
        valores = {"RECEITA_META": 1.0, "SERVICOS": None}
        com = pontuacao(valores, FAIXAS)
        sem = pontuacao(valores, FAIXAS, indicadores_validos={"RECEITA_META"})
        self.assertEqual((sem["pontos"], sem["maximo"], sem["pct"]), (20, 20, 1.0))
        self.assertEqual(com["maximo"], 30)
    def test_medalha_e_atingimento(self):
        self.assertEqual(medalha(0.96), "Diamante"); self.assertIsNone(medalha(0.5))
        self.assertIsNone(atingimento(10, 0)); self.assertAlmostEqual(atingimento(90, 100), 0.9)
    def test_projecao(self):
        valor, ating = projecao_fechamento(450, 500, 1000)
        self.assertEqual((valor, ating), (900.0, 0.9))

class TestDiarizacao(unittest.TestCase):
    def test_pesos_somam_um_e_sabado_pesa_mais(self):
        historico = [(date(2026,1,d), 200 if date(2026,1,d).weekday()==5 else 100)
                     for d in range(1,29)]
        pesos = pesos_do_mes(2026, 2, pesos_por_dia_semana(historico))
        self.assertAlmostEqual(sum(pesos.values()), 1.0, places=9)
        sabados = [v for d,v in pesos.items() if d.weekday()==5]
        segundas = [v for d,v in pesos.items() if d.weekday()==0]
        self.assertGreater(min(sabados), max(segundas))
    def test_ritmo(self):
        metas = meta_diaria(1000, {date(2026,2,1):0.5, date(2026,2,2):0.5})
        r = ritmo({date(2026,2,1):450}, metas, corte=date(2026,2,1))
        self.assertAlmostEqual(r["atingimento_ritmo"], 0.9)
        self.assertAlmostEqual(r["projecao_fechamento"], 900)

class TestCarga(unittest.TestCase):
    def test_idempotencia_e_view_numerador_denominador(self):
        from gerar_dados_sinteticos import gerar
        with tempfile.TemporaryDirectory() as tmp:
            dados = gerar(Path(tmp)/"dados")
            conn = carga.criar_banco(Path(tmp)/"demo.db")
            carga.carregar_lojas(conn, dados/"lojas.csv")
            carga.carregar_periodos(conn, dados/"periodos.csv")
            carga.carregar_faixas(conn, dados/"faixas.csv")
            r1 = carga.carregar_valores(conn, dados/"valores_receita.csv", "receita")
            r2 = carga.carregar_valores(conn, dados/"valores_receita.csv", "receita")
            self.assertEqual(r1["status"], "ok"); self.assertEqual(r2["status"], "pulado")
            row = conn.execute("SELECT valor FROM v_indicador WHERE indicador='RECEITA_META' LIMIT 1").fetchone()
            self.assertIsNotNone(row[0])
            # Recarga com arquivo alterado substitui o período sem duplicar.
            texto = (dados/"valores_receita.csv").read_text(encoding="utf-8")
            (dados/"valores_receita.csv").write_text(texto.replace(",RECEITA,",",RECEITA,",1), encoding="utf-8")
            antes = conn.execute("SELECT COUNT(*) FROM f_valor WHERE fonte='receita'").fetchone()[0]
            carga.carregar_valores(conn, dados/"valores_receita.csv", "receita")
            depois = conn.execute("SELECT COUNT(*) FROM f_valor WHERE fonte='receita'").fetchone()[0]
            self.assertEqual(antes, depois)
            conn.close()
if __name__ == "__main__":
    unittest.main()
