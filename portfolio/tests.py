from django.test import TestCase

# Create your tests here.
from unittest.mock import patch

from django.test import override_settings
from rest_framework.test import APITestCase

from accounts.models import ClienteProfile, PrestadorProfile, User

from .models import PortfolioItem


@override_settings(SECURE_SSL_REDIRECT=False)
class PortfolioApiTests(APITestCase):
    def setUp(self):
        geocode = patch("accounts.models.pegar_dados_endereco", return_value=None)
        geocode.start()
        self.addCleanup(geocode.stop)
        self.provider = self.create_user(
            "portfolio-provider@example.com",
            "prestador",
        )
        self.provider_profile = PrestadorProfile.objects.create(
            user=self.provider,
            cep="",
            rua="",
            numero_casa="",
        )
        self.other_provider = self.create_user(
            "portfolio-other@example.com",
            "prestador",
        )
        self.other_profile = PrestadorProfile.objects.create(
            user=self.other_provider,
            cep="",
            rua="",
            numero_casa="",
        )

    @staticmethod
    def create_user(email, tipo_usuario):
        return User.objects.create_user(
            username=email,
            email=email,
            nome_completo="Usuário de teste",
            tipo_usuario=tipo_usuario,
            password="senha-forte-123",
        )

    def test_prestador_cria_lista_edita_e_remove_item_do_portfolio(self):
        self.client.force_authenticate(user=self.provider)

        created = self.client.post(
            "/api/portfolio/itens/",
            {"descricao": "Pintura de sala"},
            format="multipart",
        )
        item_id = created.data["id"]
        listed = self.client.get("/api/portfolio/itens/")
        updated = self.client.patch(
            f"/api/portfolio/itens/{item_id}/",
            {"descricao": "Pintura concluída"},
            format="multipart",
        )
        deleted = self.client.delete(f"/api/portfolio/itens/{item_id}/")

        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["descricao"], "Pintura de sala")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.data["results"][0]["id"], item_id)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.data["descricao"], "Pintura concluída")
        self.assertEqual(deleted.status_code, 204)
        self.assertFalse(PortfolioItem.objects.filter(pk=item_id).exists())

    def test_portfolio_is_scoped_to_logged_in_provider(self):
        PortfolioItem.objects.create(
            prestador=self.provider_profile,
            descricao="Meu trabalho",
        )
        PortfolioItem.objects.create(
            prestador=self.other_profile,
            descricao="Trabalho de outra pessoa",
        )
        self.client.force_authenticate(user=self.provider)

        response = self.client.get("/api/portfolio/itens/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["descricao"], "Meu trabalho")

    def test_cliente_nao_lista_portfolio_de_terceiros(self):
        client = self.create_user("portfolio-client@example.com", "cliente")
        ClienteProfile.objects.create(
            user=client,
            cep="",
            rua="",
            numero_casa="",
        )
        self.client.force_authenticate(user=client)

        response = self.client.get("/api/portfolio/itens/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 0)
