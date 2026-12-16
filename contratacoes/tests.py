from unittest.mock import patch

from django.test import override_settings
from rest_framework.test import APITestCase

from accounts.models import ClienteProfile, PrestadorProfile, User
from servicos.models import CategoriaServico, Servico

from .models import SolicitacaoContato


@override_settings(SECURE_SSL_REDIRECT=False)
class ContratacaoApiTests(APITestCase):
    def setUp(self):
        self.geocode_patch = patch(
            "accounts.models.pegar_dados_endereco",
            return_value=None,
        )
        self.geocode_patch.start()
        self.addCleanup(self.geocode_patch.stop)

        categoria = CategoriaServico.objects.create(nome="Reformas")
        self.servico = Servico.objects.create(
            nome="Pintura",
            categoria=categoria,
        )
        self.cliente = User.objects.create_user(
            username="cliente-contract@example.com",
            email="cliente-contract@example.com",
            nome_completo="Cliente Teste",
            tipo_usuario="cliente",
            password="senha-forte-123",
        )
        self.cliente_profile = ClienteProfile.objects.create(
            user=self.cliente,
            telefone_contato="11988887777",
            cep="",
            rua="",
            numero_casa="",
        )
        self.prestador = User.objects.create_user(
            username="prestador-contract@example.com",
            email="prestador-contract@example.com",
            nome_completo="Prestador Teste",
            tipo_usuario="prestador",
            password="senha-forte-123",
        )
        self.prestador_profile = PrestadorProfile.objects.create(
            user=self.prestador,
            telefone_publico="11999990000",
            cep="",
            rua="",
            numero_casa="",
            servico=self.servico,
        )

    def create_solicitacao(self):
        return SolicitacaoContato.objects.create(
            cliente=self.cliente,
            prestador=self.prestador,
            servico=self.servico,
        )

    def test_cliente_inicia_contato_e_recebe_link_whatsapp(self):
        self.client.force_authenticate(user=self.cliente)

        response = self.client.post(
            "/api/contratacoes/iniciar/",
            {"prestador_id": self.prestador.pk, "servico": self.servico.pk},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertIn("phone=5511999990000", response.data["whatsapp_url"])
        self.assertEqual(SolicitacaoContato.objects.count(), 1)

    def test_usuario_nao_pode_iniciar_contato_consigo_mesmo(self):
        self.client.force_authenticate(user=self.prestador)

        response = self.client.post(
            "/api/contratacoes/iniciar/",
            {"prestador_id": self.prestador.pk, "servico": self.servico.pk},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(SolicitacaoContato.objects.exists())

    def test_contato_rejeita_prestador_sem_telefone(self):
        self.prestador_profile.telefone_publico = ""
        self.prestador_profile.save()
        self.client.force_authenticate(user=self.cliente)

        response = self.client.post(
            "/api/contratacoes/iniciar/",
            {"prestador_id": self.prestador.pk, "servico": self.servico.pk},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(SolicitacaoContato.objects.count(), 1)

    def test_cliente_e_prestador_listam_suas_solicitacoes(self):
        solicitacao = self.create_solicitacao()

        self.client.force_authenticate(user=self.cliente)
        client_response = self.client.get("/api/contratacoes/cliente/solicitacoes/")
        self.client.force_authenticate(user=self.prestador)
        provider_response = self.client.get(
            "/api/contratacoes/prestador/solicitacoes/"
        )

        self.assertEqual(client_response.status_code, 200)
        self.assertEqual(provider_response.status_code, 200)
        self.assertEqual(client_response.data["results"][0]["id"], solicitacao.pk)
        self.assertEqual(provider_response.data["results"][0]["id"], solicitacao.pk)

    def test_prestador_conclui_servico_e_gera_link_para_avaliacao(self):
        solicitacao = self.create_solicitacao()
        self.client.force_authenticate(user=self.prestador)

        response = self.client.post(
            f"/api/contratacoes/solicitacoes/{solicitacao.pk}/concluir/"
        )

        solicitacao.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(solicitacao.servico_realizado)
        self.assertIsNotNone(solicitacao.data_conclusao)
        self.assertIn("phone=5511988887777", response.data["whatsapp_url"])

    def test_nao_realizado_atualiza_contador_e_nao_aceita_repeticao(self):
        solicitacao = self.create_solicitacao()
        self.client.force_authenticate(user=self.prestador)

        response = self.client.post(
            f"/api/contratacoes/solicitacoes/{solicitacao.pk}/nao-realizado/"
        )
        repeated = self.client.post(
            f"/api/contratacoes/solicitacoes/{solicitacao.pk}/nao-realizado/"
        )

        self.prestador_profile.refresh_from_db()
        solicitacao.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(solicitacao.servico_realizado)
        self.assertEqual(self.prestador_profile.servicos_nao_realizados_cache, 1)
        self.assertEqual(repeated.status_code, 400)

    def test_somente_prestador_da_solicitacao_pode_finaliza_la(self):
        solicitacao = self.create_solicitacao()
        outro_prestador = User.objects.create_user(
            username="outro-provider@example.com",
            email="outro-provider@example.com",
            nome_completo="Outro Prestador",
            tipo_usuario="prestador",
            password="senha-forte-123",
        )
        self.client.force_authenticate(user=outro_prestador)

        response = self.client.post(
            f"/api/contratacoes/solicitacoes/{solicitacao.pk}/concluir/"
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(solicitacao.data_conclusao)