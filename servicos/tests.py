from django.test import override_settings
from rest_framework.test import APITestCase

from .models import CategoriaServico, Servico


@override_settings(SECURE_SSL_REDIRECT=False)
class CatalogoServicoAPITests(APITestCase):
    def setUp(self):
        self.categoria = CategoriaServico.objects.create(
            nome="Reformas",
            descricao="Serviços para casa",
        )
        self.servico = Servico.objects.create(
            nome="Pintura",
            descricao="Pintura residencial",
            categoria=self.categoria,
        )

    def test_categoria_simples_nao_inclui_servicos(self):
        response = self.client.get("/api/servicos/categorias/")

        self.assertEqual(response.status_code, 200)
        item = response.data["results"][0]
        self.assertEqual(item["nome"], "Reformas")
        self.assertNotIn("servicos", item)

    def test_categoria_pode_incluir_servicos(self):
        response = self.client.get(
            "/api/servicos/categorias/",
            {"include_servicos": "true"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["results"][0]["servicos"][0]["nome"],
            "Pintura",
        )

    def test_lista_servicos_e_recurso_individual(self):
        lista = self.client.get("/api/servicos/servicos/")
        detalhe = self.client.get(f"/api/servicos/servicos/{self.servico.pk}/")

        self.assertEqual(lista.status_code, 200)
        self.assertEqual(lista.data["results"][0]["nome"], "Pintura")
        self.assertEqual(detalhe.status_code, 200)
        self.assertEqual(detalhe.data["descricao"], "Pintura residencial")

    def test_catalogo_rejeita_escrita(self):
        response = self.client.post(
            "/api/servicos/servicos/",
            {"nome": "Instalação", "categoria": self.categoria.pk},
            format="json",
        )

        self.assertEqual(response.status_code, 405)