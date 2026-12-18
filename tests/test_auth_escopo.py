import os, re, sys, tempfile, unittest
from pathlib import Path
RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src")); sys.path.insert(0, str(RAIZ / "simulacao"))
os.environ["PBKDF2_ITER"] = "1000"  # só p/ teste rápido; produção usa o padrão
from comercial import auth
from executar_simulacao import preparar_bancos

class TestAuth(unittest.TestCase):
    def test_hash_e_verificacao(self):
        blob = auth.hash_senha("senha-ficticia-de-teste")
        self.assertTrue(auth.verificar_senha(blob, "senha-ficticia-de-teste"))
        self.assertFalse(auth.verificar_senha(blob, "outra-senha-ficticia"))
        self.assertNotIn(b"senha-ficticia", blob)
    def test_escopos(self):
        self.assertTrue(auth.escopo_valido("loja", "LOJA:1001"))
        self.assertFalse(auth.escopo_valido("loja", "ALL"))
        self.assertFalse(auth.escopo_valido("regional", "LOJA:1001"))
        self.assertEqual(auth.interpretar_escopo("regional", "REG:NORTE"), ("REG", "NORTE"))

class TestRotasEEscopo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        preparar_bancos(base/"dados", base/"ind.db", base/"auth.db")
        from comercial.app import criar_app
        cls.app = criar_app({"SECRET_KEY":"segredo-de-teste", "DB_INDICADORES":str(base/"ind.db"),
                             "DB_AUTH":str(base/"auth.db"), "TESTING":True,
                             "SESSION_COOKIE_SECURE":False})
    @classmethod
    def tearDownClass(cls): cls.tmp.cleanup()
    def login(self, cliente, usuario, senha):
        html = cliente.get("/login").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        return cliente.post("/login", data={"username":usuario,"password":senha,"csrf_token":token})
    def test_sem_login_e_csrf(self):
        c = self.app.test_client()
        self.assertEqual(c.get("/mes").status_code, 302)
        self.assertEqual(c.post("/login", data={"username":"admin_demo","password":"demo-admin-2026"}).status_code, 400)
    def test_admin_acessa_tudo(self):
        c = self.app.test_client(); self.login(c, "admin_demo", "demo-admin-2026")
        for rota in ("/mes","/dia","/lojas","/loja/2001","/historico","/projecao","/admin"):
            self.assertEqual(c.get(rota).status_code, 200, rota)
    def test_loja_restrita(self):
        c = self.app.test_client(); self.login(c, "loja_demo", "demo-loja-2026")
        self.assertEqual(c.get("/loja/1001").status_code, 200)
        self.assertIn(c.get("/loja/2001").status_code, (302,403))
        self.assertIn(c.get("/admin").status_code, (302,403))
        self.assertIn(c.get("/lojas").status_code, (302,403))
    def test_regional_restrita(self):
        c = self.app.test_client(); self.login(c, "regional_demo", "demo-regional-2026")
        self.assertEqual(c.get("/loja/1002").status_code, 200)
        self.assertEqual(c.get("/loja/2001").status_code, 403)
        self.assertEqual(c.get("/admin").status_code, 302)
    def test_sql_injection_no_login(self):
        c = self.app.test_client()
        resp = self.login(c, "admin_demo' OR '1'='1", "qualquer-senha")
        self.assertEqual(resp.status_code, 200)  # volta ao login, sem sessão
        self.assertEqual(c.get("/mes").status_code, 302)
    def test_logout_exige_post(self):
        c = self.app.test_client(); self.login(c, "admin_demo", "demo-admin-2026")
        self.assertEqual(c.get("/logout").status_code, 405)
if __name__ == "__main__":
    unittest.main()
