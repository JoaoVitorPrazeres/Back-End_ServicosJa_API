from unittest.mock import patch

from django.test import override_settings
from rest_framework.test import APITestCase

from accounts.models import ClienteProfile, PrestadorProfile, User
from contratacoes.models import SolicitacaoContato
from servicos.models import CategoriaServico, Servico

from .models import Avaliacao


@override_settings(SECURE_SSL_REDIRECT=False)
class AvaliacaoApiTests(APITestCase):
    def setUp(self):
        geocode = patch("accounts.models.pegar_dados_endereco", return_value=None)
        geocode.start()
        self.addCleanup(geocode.stop)
        categoria = CategoriaServico.objects.create(nome="Reformas")
        self.servico = Servico.objects.create(nome="Pintura", categoria=categoria)
        self.cliente = self.create_user(
            "cliente-review@example.com",
            "cliente",
            "Cliente Avaliador",
        )
        ClienteProfile.objects.create(
            user=self.cliente,
            cep="",
            rua="",
            numero_casa="",
        )
        self.prestador = self.create_user(
            "prestador-review@example.com",
            "prestador",
            "Prestador Avaliado",
        )
        PrestadorProfile.objects.create(
            user=self.prestador,
            cep="",
            rua="",
            numero_casa="",
        )

    @staticmethod
    def create_user(email, tipo_usuario, nome):
        return User.objects.create_user(
            username=email,
            email=email,
            nome_completo=nome,
            tipo_usuario=tipo_usuario,
            password="senha-forte-123",
        )

    def create_solicitacao(self, *, cliente=None, realizada=True):
        return SolicitacaoContato.objects.create(
            cliente=cliente or self.cliente,
            prestador=self.prestador,
            servico=self.servico,
            servico_realizado=realizada,
        )

    def test_cliente_avalia_servico_concluido_e_nao_duplica_avaliacao(self):
        solicitacao = self.create_solicitacao()
        self.client.force_authenticate(user=self.cliente)
        payload = {
            "solicitacao_contato_id": solicitacao.pk,
            "nota": 5,
            "comentario": "Ótimo atendimento",
        }

        created = self.client.post(
            "/api/avaliacoes/",
            payload,
            format="json",
        )
        duplicate = self.client.post(
            "/api/avaliacoes/",
            payload,
            format="json",
        )

        self.assertEqual(created.status_code, 201)
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(Avaliacao.objects.count(), 1)

    def test_nao_permite_avaliar_servico_nao_concluido_ou_de_outro_cliente(self):
        incomplete = self.create_solicitacao(realizada=False)
        other_client = self.create_user(
            "other-reviewer@example.com",
            "cliente",
            "Outro Cliente",
        )
        not_owned = self.create_solicitacao(cliente=other_client)
        self.client.force_authenticate(user=self.cliente)

        incomplete_response = self.client.post(
            "/api/avaliacoes/",
            {"solicitacao_contato_id": incomplete.pk, "nota": 4},
            format="json",
        )
        ownership_response = self.client.post(
            "/api/avaliacoes/",
            {"solicitacao_contato_id": not_owned.pk, "nota": 4},
            format="json",
        )

        self.assertEqual(incomplete_response.status_code, 400)
        self.assertEqual(ownership_response.status_code, 400)
        self.assertFalse(Avaliacao.objects.exists())

    def test_nota_fora_do_intervalo_e_rejeitada(self):
        solicitacao = self.create_solicitacao()
        self.client.force_authenticate(user=self.cliente)

        response = self.client.post(
            "/api/avaliacoes/",
            {"solicitacao_contato_id": solicitacao.pk, "nota": 6},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Avaliacao.objects.exists())

    def test_listagem_filtra_por_prestador_nota_e_minhas_com_estatisticas(self):
        first = self.create_solicitacao()
        second = self.create_solicitacao()
        Avaliacao.objects.create(solicitacao_contato=first, nota=4)
        Avaliacao.objects.create(solicitacao_contato=second, nota=5)
        self.client.force_authenticate(user=self.cliente)

        response = self.client.get(
            "/api/avaliacoes/listar/",
            {
                "minhas": "true",
                "prestador": self.prestador.pk,
                "nota_minima": "5",
                "ordenar": "maior_nota",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["nota"], 5)
        self.assertEqual(response.data["estatisticas"]["total_avaliacoes"], 1)
        self.assertEqual(
            response.data["estatisticas"]["distribuicao"]["estrelas_5"]["porcentagem"],
            100,
        )

    def test_listagem_vazia_e_detalhe_da_avaliacao(self):
        empty = self.client.get("/api/avaliacoes/listar/")
        solicitacao = self.create_solicitacao()
        avaliacao = Avaliacao.objects.create(
            solicitacao_contato=solicitacao,
            nota=3,
        )
        detail = self.client.get(f"/api/avaliacoes/{avaliacao.pk}/")

        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.data["estatisticas"]["media_geral"], 0)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.data["prestador_nome"], "Prestador Avaliado")
        self.assertIsNone(detail.data["prestador_foto"])