from datetime import date, timedelta
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.test import override_settings
from django.utils import timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from requests.exceptions import RequestException
from rest_framework.test import APITestCase
from accounts.models import (
    User,
    ClienteProfile,
    PrestadorProfile,
    pegar_dados_endereco,
)
from servicos.models import CategoriaServico, Servico, PrestadorServicos
from portfolio.models import PortfolioItem
from contratacoes.models import SolicitacaoContato
from avaliacoes.models import Avaliacao
from accounts.views import calcular_distancia
from accounts.validators import (
    clean_digits,
    validar_cep,
    validar_cpf,
    validar_data_nascimento,
    validar_telefone,
)


class ValidatorsTests(SimpleTestCase):
    def test_clean_digits_handles_empty_and_formatted_values(self):
        self.assertEqual(clean_digits(None), "")
        self.assertEqual(clean_digits("(11) 99999-0000"), "11999990000")

    def test_validar_cpf_accepts_formatted_valid_cpf(self):
        self.assertEqual(validar_cpf("529.982.247-25"), "52998224725")

    def test_validar_cpf_rejects_wrong_length_repeated_and_bad_digits(self):
        for cpf in ("123", "11111111111", "52998224724"):
            with self.subTest(cpf=cpf), self.assertRaises(ValidationError):
                validar_cpf(cpf)

    def test_validar_telefone_normalizes_and_rejects_wrong_length(self):
        self.assertEqual(validar_telefone("(11) 99999-0000"), "11999990000")
        with self.assertRaises(ValidationError):
            validar_telefone("1199990000")

    def test_validar_cep_normalizes_and_rejects_wrong_length(self):
        self.assertEqual(validar_cep("01001-000"), "01001000")
        with self.assertRaises(ValidationError):
            validar_cep("12345")

    def test_validar_data_nascimento_allows_empty_and_past_dates(self):
        self.assertIsNone(validar_data_nascimento(None))
        yesterday = date.today() - timedelta(days=1)
        self.assertEqual(validar_data_nascimento(yesterday), yesterday)

    def test_validar_data_nascimento_rejects_future_dates(self):
        with self.assertRaises(ValidationError):
            validar_data_nascimento(date.today() + timedelta(days=1))


class GeocodingTests(SimpleTestCase):
    def test_invalid_cep_returns_none_without_external_requests(self):
        with patch("accounts.models.requests.get") as get:
            self.assertIsNone(pegar_dados_endereco("123", "Rua", "1"))

        get.assert_not_called()

    def test_brasilapi_coordinates_support_dict_and_list_shapes(self):
        responses = [
            {
                "city": "São Paulo",
                "neighborhood": "Sé",
                "state": "SP",
                "location": {
                    "coordinates": {"latitude": -23.55, "longitude": -46.63}
                },
            },
            {
                "city": "São Paulo",
                "neighborhood": "Sé",
                "state": "SP",
                "location": {"coordinates": [-46.63, -23.55]},
            },
        ]

        for data in responses:
            with self.subTest(coordinates=data["location"]["coordinates"]):
                with patch("accounts.models.requests.get") as get:
                    get.return_value.status_code = 200
                    get.return_value.json.return_value = data

                    address = pegar_dados_endereco("01001-000", "Rua", "1")

                self.assertEqual(address["cidade"], "São Paulo")
                self.assertEqual(address["bairro"], "Sé")
                self.assertEqual(address["latitude"], Decimal("-23.55000000"))
                self.assertEqual(address["longitude"], Decimal("-46.63000000"))

    def test_falls_back_to_viacep_and_nominatim_coordinates(self):
        location = SimpleNamespace(latitude=-23.55, longitude=-46.63)
        brasilapi = Mock(status_code=503)
        viacep = Mock()
        viacep.json.return_value = {
            "localidade": "São Paulo",
            "bairro": "Sé",
            "uf": "SP",
            "logradouro": "Praça da Sé",
        }

        with (
            patch("accounts.models.requests.get", side_effect=[brasilapi, viacep]),
            patch("accounts.models.Nominatim") as nominatim,
        ):
            nominatim.return_value.geocode.return_value = location
            address = pegar_dados_endereco("01001000", "Rua Nova", "25")

        self.assertEqual(address["latitude"], Decimal("-23.55000000"))
        self.assertEqual(address["longitude"], Decimal("-46.63000000"))
        self.assertEqual(address["estado"], "SP")
        self.assertEqual(
            nominatim.return_value.geocode.call_args.args[0],
            "Rua Nova, 25, São Paulo - SP, Brasil",
        )

    def test_fallback_retries_after_nominatim_failure(self):
        brasilapi = Mock(status_code=500)
        viacep = Mock()
        viacep.json.return_value = {
            "localidade": "São Paulo",
            "bairro": "Sé",
            "uf": "SP",
        }
        location = SimpleNamespace(latitude=-23.55, longitude=-46.63)

        with (
            patch("accounts.models.requests.get", side_effect=[brasilapi, viacep]),
            patch("accounts.models.Nominatim") as nominatim,
            patch("accounts.models.sleep") as sleep,
        ):
            nominatim.return_value.geocode.side_effect = [
                RequestException("temporary lookup failure"),
                None,
                location,
            ]
            address = pegar_dados_endereco("01001000", "", "")

        self.assertEqual(address["latitude"], Decimal("-23.55000000"))
        self.assertEqual(nominatim.return_value.geocode.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_fallback_returns_address_when_nominatim_has_no_match(self):
        brasilapi = Mock(status_code=500)
        viacep = Mock()
        viacep.json.return_value = {
            "localidade": "São Paulo",
            "bairro": "Sé",
            "uf": "SP",
        }

        with (
            patch("accounts.models.requests.get", side_effect=[brasilapi, viacep]),
            patch("accounts.models.Nominatim") as nominatim,
            patch("accounts.models.sleep"),
        ):
            nominatim.return_value.geocode.return_value = None
            address = pegar_dados_endereco("01001000", "", "")

        self.assertEqual(address["cidade"], "São Paulo")
        self.assertIsNone(address["latitude"])
        self.assertIsNone(address["longitude"])

    def test_failed_brasilapi_and_invalid_viacep_return_none(self):
        invalid_viacep = Mock()
        invalid_viacep.json.return_value = {"erro": True}

        with patch(
            "accounts.models.requests.get",
            side_effect=[RequestException("network error"), invalid_viacep],
        ):
            address = pegar_dados_endereco("01001000", "Rua", "1")

        self.assertIsNone(address)


class ProfileModelBehaviorTests(TestCase):
    def create_user(self, email, tipo_usuario, nome):
        return User.objects.create_user(
            username=email,
            email=email,
            nome_completo=nome,
            tipo_usuario=tipo_usuario,
            password="senha-forte-123",
        )

    def test_user_name_and_age_helpers(self):
        user = self.create_user(
            "model-client@example.com",
            "cliente",
            "Maria da Silva",
        )

        self.assertEqual(user.get_full_name(), "Maria da Silva")
        self.assertEqual(user.get_short_name(), "Maria")
        self.assertEqual(user.idade, 0)

        user.dt_nascimento = date.today() - timedelta(days=365 * 30)
        user.save()
        self.assertGreaterEqual(user.idade, 29)

    def test_short_name_falls_back_to_email_for_empty_name(self):
        user = self.create_user(
            "empty-name@example.com",
            "cliente",
            "",
        )

        self.assertEqual(user.get_short_name(), user.email)

    def test_user_cannot_change_type_after_profile_creation(self):
        user = self.create_user(
            "profile-type@example.com",
            "cliente",
            "Cliente",
        )
        ClienteProfile.objects.create(
            user=user,
            cep="",
            rua="",
            numero_casa="",
        )
        user.tipo_usuario = "prestador"

        with self.assertRaises(ValidationError):
            user.save()

    def test_profile_saves_geocoded_address_and_normalizes_phone(self):
        geocoded = {
            "latitude": Decimal("-23.55000000"),
            "longitude": Decimal("-46.63000000"),
            "cidade": "São Paulo",
            "bairro": "Sé",
            "estado": "SP",
        }
        client = self.create_user(
            "geo-client@example.com",
            "cliente",
            "Cliente",
        )
        provider = self.create_user(
            "geo-provider@example.com",
            "prestador",
            "Prestador",
        )

        with patch(
            "accounts.models.pegar_dados_endereco",
            return_value=geocoded,
        ) as geocode:
            client_profile = ClienteProfile.objects.create(
                user=client,
                telefone_contato="(11) 99999-0000",
                cep="01001000",
                rua="Praça da Sé",
                numero_casa="10",
            )
            provider_profile = PrestadorProfile.objects.create(
                user=provider,
                telefone_publico="(11) 98888-7777",
                cep="01001000",
                rua="Praça da Sé",
                numero_casa="20",
            )

        self.assertEqual(geocode.call_count, 2)
        self.assertEqual(client_profile.telefone_contato, "11999990000")
        self.assertEqual(provider_profile.telefone_publico, "11988887777")
        self.assertEqual(client_profile.cidade, "São Paulo")
        self.assertEqual(provider_profile.latitude, geocoded["latitude"])

    def test_profiles_only_repeat_geocoding_after_address_changes(self):
        client = self.create_user(
            "address-client@example.com",
            "cliente",
            "Cliente",
        )
        profile = ClienteProfile.objects.create(
            user=client,
            cep="",
            rua="",
            numero_casa="",
        )

        with patch(
            "accounts.models.pegar_dados_endereco",
            return_value={
                "latitude": Decimal("-23.55000000"),
                "longitude": Decimal("-46.63000000"),
                "cidade": "São Paulo",
                "bairro": "Sé",
                "estado": "SP",
            },
        ) as geocode:
            profile.cep = "01001000"
            profile.rua = "Rua Nova"
            profile.numero_casa = "5"
            profile.save()

            self.assertEqual(geocode.call_count, 1)
            profile.telefone_contato = "11999990000"
            profile.save()

        self.assertEqual(geocode.call_count, 1)
        self.assertEqual(profile.cidade, "São Paulo")


@override_settings(
    GOOGLE_CLIENT_ID="google-client-id",
    SECURE_SSL_REDIRECT=False,
)
class GoogleAuthTests(APITestCase):
    endpoint = "/api/auth/google/"

    def setUp(self):
        self.claims = {
            "sub": "google-sub-123",
            "email": "google.user@example.com",
            "email_verified": True,
            "name": "Google User",
        }
        verifier = patch(
            "accounts.views.id_token.verify_oauth2_token",
            return_value=self.claims,
        )
        self.verify_token = verifier.start()
        self.addCleanup(verifier.stop)

    def post_google(self, **payload):
        return self.client.post(
            self.endpoint,
            {"id_token": "valid-google-id-token", **payload},
            format="json",
        )

    def test_existing_user_is_linked_and_receives_jwt_tokens(self):
        user = User.objects.create_user(
            username=self.claims["email"],
            email=self.claims["email"],
            nome_completo="Existing User",
            tipo_usuario="cliente",
            password="local-password",
        )
        profile = ClienteProfile.objects.create(
            user=user,
            cep="",
            rua="",
            numero_casa="",
        )

        response = self.post_google()

        user.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(user.google_sub, self.claims["sub"])
        self.assertEqual(response.data["user_id"], user.pk)
        self.assertEqual(response.data["profile_id"], profile.pk)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)
        self.verify_token.assert_called_once()

    def test_first_login_creates_cliente_with_unusable_password(self):
        response = self.post_google(tipo_perfil="cliente")

        user = User.all_objects.get(email=self.claims["email"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(user.tipo_usuario, "cliente")
        self.assertFalse(user.has_usable_password())
        self.assertEqual(user.google_sub, self.claims["sub"])
        self.assertTrue(ClienteProfile.objects.filter(user=user).exists())
        self.assertFalse(PrestadorProfile.objects.filter(user=user).exists())

    def test_first_login_creates_prestador_profile(self):
        response = self.post_google(tipo_perfil="prestador")

        user = User.all_objects.get(email=self.claims["email"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(user.tipo_usuario, "prestador")
        self.assertFalse(user.has_usable_password())
        self.assertTrue(PrestadorProfile.objects.filter(user=user).exists())

    def test_invalid_google_token_returns_401(self):
        self.verify_token.side_effect = ValueError("invalid token")

        response = self.post_google(tipo_perfil="cliente")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["code"], "invalid_google_token")
        self.assertFalse(User.all_objects.exists())

    def test_unverified_google_email_returns_401(self):
        self.claims["email_verified"] = False

        response = self.post_google(tipo_perfil="cliente")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["code"], "unverified_google_identity")
        self.assertFalse(User.all_objects.exists())

    def test_google_verification_transport_error_returns_503(self):
        from google.auth.exceptions import TransportError

        self.verify_token.side_effect = TransportError("Google unavailable")

        response = self.post_google(tipo_perfil="cliente")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data["code"], "google_verification_unavailable")
        self.assertFalse(User.all_objects.exists())

    def test_soft_deleted_user_cannot_sign_in(self):
        user = User.objects.create_user(
            username=self.claims["email"],
            email=self.claims["email"],
            nome_completo="Deleted User",
            tipo_usuario="cliente",
            password="local-password",
        )
        user.delete()

        response = self.post_google(tipo_perfil="cliente")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["code"], "account_disabled")
        self.assertFalse(response.data.get("access"))

    def test_new_user_must_choose_profile_before_account_creation(self):
        response = self.post_google()

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], "profile_type_required")
        self.assertFalse(User.all_objects.exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class AccountsApiTests(APITestCase):
    def setUp(self):
        geocode = patch("accounts.models.pegar_dados_endereco", return_value=None)
        geocode.start()
        self.addCleanup(geocode.stop)
        self.categoria = CategoriaServico.objects.create(nome="Reformas")
        self.servico = Servico.objects.create(
            nome="Pintura",
            categoria=self.categoria,
        )

    def create_user(self, email, tipo_usuario, nome="Pessoa Teste"):
        return User.objects.create_user(
            username=email,
            email=email,
            nome_completo=nome,
            tipo_usuario=tipo_usuario,
            password="senha-forte-123",
        )

    def create_cliente(self, email="cliente-api@example.com"):
        user = self.create_user(email, "cliente", "Cliente API")
        profile = ClienteProfile.objects.create(
            user=user,
            telefone_contato="11999990000",
            cep="",
            rua="",
            numero_casa="",
        )
        return user, profile

    def create_prestador(
        self,
        email,
        nome,
        *,
        service=None,
        latitude=10,
        longitude=10,
        note=5,
        phone="11999990000",
    ):
        user = self.create_user(email, "prestador", nome)
        profile = PrestadorProfile.objects.create(
            user=user,
            telefone_publico=phone,
            cep="",
            rua="",
            numero_casa="",
            servico=service,
            latitude=latitude,
            longitude=longitude,
            nota_media_cache=note,
            disponibilidade=True,
            possui_material_proprio=True,
            atende_fim_de_semana=True,
        )
        return user, profile

    def test_cliente_registration_creates_user_profile_and_tokens(self):
        response = self.client.post(
            "/api/accounts/registro/cliente/",
            {
                "email": "new-client@example.com",
                "nome_completo": "Novo Cliente",
                "dt_nascimento": "01/01/1990",
                "genero": "M",
                "cpf": "529.982.247-25",
                "password": "senha-forte-123",
                "password2": "senha-forte-123",
                "telefone_contato": "(11) 99999-0000",
                "cep": "01001-000",
                "rua": "Praça da Sé",
                "numero_casa": "10",
            },
            format="json",
        )

        user = User.all_objects.get(email="new-client@example.com")
        self.assertEqual(response.status_code, 201)
        self.assertTrue(hasattr(user, "perfil_cliente"))
        self.assertTrue(user.check_password("senha-forte-123"))
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)

    def test_cliente_registration_rejects_mismatched_passwords(self):
        response = self.client.post(
            "/api/accounts/registro/cliente/",
            {
                "email": "bad-client@example.com",
                "nome_completo": "Cliente",
                "dt_nascimento": "01/01/1990",
                "genero": "M",
                "cpf": "52998224725",
                "password": "senha-forte-123",
                "password2": "senha-diferente",
                "telefone_contato": "11999990000",
                "cep": "01001000",
                "rua": "Praça da Sé",
                "numero_casa": "10",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.all_objects.filter(email="bad-client@example.com").exists())

    def test_prestador_registration_checks_category_and_creates_profile(self):
        response = self.client.post(
            "/api/accounts/registro/prestador/",
            {
                "email": "new-provider@example.com",
                "nome_completo": "Novo Prestador",
                "dt_nascimento": "01/01/1990",
                "genero": "M",
                "cpf": "52998224725",
                "password": "senha-forte-123",
                "password2": "senha-forte-123",
                "telefone_publico": "11999990000",
                "cep": "01001000",
                "rua": "Praça da Sé",
                "numero_casa": "10",
                "disponibilidade": True,
                "categoria": self.categoria.pk,
                "servico": self.servico.pk,
            },
            format="json",
        )

        user = User.all_objects.get(email="new-provider@example.com")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(user.tipo_usuario, "prestador")
        self.assertEqual(user.perfil_prestador.servico, self.servico)
        self.assertEqual(response.data["profile_id"], user.perfil_prestador.pk)

    def test_prestador_registration_rejects_service_from_other_category(self):
        other_category = CategoriaServico.objects.create(nome="Limpeza")

        response = self.client.post(
            "/api/accounts/registro/prestador/",
            {
                "email": "invalid-provider@example.com",
                "nome_completo": "Prestador",
                "dt_nascimento": "01/01/1990",
                "genero": "M",
                "cpf": "52998224725",
                "password": "senha-forte-123",
                "password2": "senha-forte-123",
                "telefone_publico": "11999990000",
                "cep": "01001000",
                "rua": "Praça da Sé",
                "numero_casa": "10",
                "disponibilidade": True,
                "categoria": other_category.pk,
                "servico": self.servico.pk,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            User.all_objects.filter(email="invalid-provider@example.com").exists()
        )

    def test_custom_login_returns_profile_metadata(self):
        user, profile = self.create_cliente()

        response = self.client.post(
            "/api/auth/token/login/",
            {"email": user.email, "password": "senha-forte-123"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["user_id"], user.pk)
        self.assertEqual(response.data["profile_id"], profile.pk)
        self.assertEqual(response.data["tipo_usuario"], "cliente")

    def test_profile_endpoint_updates_user_and_nested_client_profile(self):
        user, profile = self.create_cliente()
        self.client.force_authenticate(user=user)

        response = self.client.patch(
            "/api/accounts/me/",
            {
                "nome_completo": "Nome Atualizado",
                "perfil_cliente": {
                    "telefone_contato": "11888887777",
                    "cep": "01001000",
                    "rua": "Rua Nova",
                    "numero_casa": "20",
                },
            },
            format="json",
        )

        user.refresh_from_db()
        profile.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(user.nome_completo, "Nome Atualizado")
        self.assertEqual(profile.rua, "Rua Nova")
        self.assertNotIn("perfil_prestador", response.data)

    def test_prestador_profile_edit_updates_biography(self):
        user, profile = self.create_prestador(
            "provider-edit@example.com",
            "Prestador",
        )
        self.client.force_authenticate(user=user)

        response = self.client.patch(
            "/api/accounts/perfil/prestador/editar/",
            {"biografia": "Atendo toda a cidade"},
            format="json",
        )

        profile.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(profile.biografia, "Atendo toda a cidade")

    def test_favorites_add_list_and_remove_provider(self):
        client, _ = self.create_cliente()
        _, provider = self.create_prestador(
            "favorite-provider@example.com",
            "Prestador Favorito",
            service=self.servico,
        )
        self.client.force_authenticate(user=client)

        added = self.client.post(
            "/api/accounts/favoritos/",
            {"prestador_id": provider.pk},
            format="json",
        )
        listed = self.client.get("/api/accounts/favoritos/")
        removed = self.client.post(
            "/api/accounts/favoritos/",
            {"prestador_id": provider.pk},
            format="json",
        )

        self.assertEqual(added.status_code, 201)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.data[0]["id"], provider.pk)
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(client.perfil_cliente.favoritos.exists())

    def test_favorites_reject_provider_and_invalid_ids(self):
        client, _ = self.create_cliente()
        provider_user, _ = self.create_prestador(
            "favorite-provider-2@example.com",
            "Prestador",
        )

        self.client.force_authenticate(user=provider_user)
        self.assertEqual(self.client.get("/api/accounts/favoritos/").status_code, 403)
        self.assertEqual(
            self.client.post("/api/accounts/favoritos/", {"prestador_id": 1}).status_code,
            403,
        )

        self.client.force_authenticate(user=client)
        missing_id = self.client.post("/api/accounts/favoritos/", {}, format="json")
        unknown_id = self.client.post(
            "/api/accounts/favoritos/",
            {"prestador_id": 999999},
            format="json",
        )
        self.assertEqual(missing_id.status_code, 400)
        self.assertEqual(unknown_id.status_code, 404)

    def test_provider_list_filters_orders_by_distance_and_hides_public_phone(self):
        _, close = self.create_prestador(
            "close-provider@example.com",
            "Provider Close",
            service=self.servico,
            latitude=10,
            longitude=10,
            note=4.5,
        )
        _, far = self.create_prestador(
            "far-provider@example.com",
            "Provider Far",
            service=self.servico,
            latitude=12,
            longitude=12,
            note=5,
        )

        response = self.client.get(
            "/api/accounts/prestadores/",
            {
                "nome": "Provider",
                "nome_servico": "Pintura",
                "servico": self.servico.pk,
                "categoria": self.categoria.pk,
                "possui_material_proprio": "true",
                "disponibilidade": "true",
                "atende_fim_de_semana": "true",
                "nota_minima": "4",
                "melhor_avaliado": "true",
                "latitude": "10",
                "longitude": "10",
                "ordenar_por_distancia": "true",
            },
        )

        results = response.data["results"]
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in results], [close.pk, far.pk])
        self.assertNotIn("telefone_publico", results[0])
        self.assertLess(results[0]["distancia"], results[1]["distancia"])

    def test_authenticated_cliente_sees_provider_phone(self):
        client, _ = self.create_cliente()
        _, provider = self.create_prestador(
            "visible-phone@example.com",
            "Provider Phone",
            service=self.servico,
        )
        self.client.force_authenticate(user=client)

        response = self.client.get(
            f"/api/accounts/prestadores/{provider.pk}/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["telefone_publico"], "11999990000")

    def test_provider_list_ignores_invalid_minimum_rating(self):
        self.create_prestador(
            "invalid-rating-filter@example.com",
            "Provider",
            service=self.servico,
        )

        response = self.client.get(
            "/api/accounts/prestadores/",
            {"nota_minima": "not-a-number"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)

    def test_calcular_distancia_handles_valid_and_invalid_coordinates(self):
        self.assertEqual(calcular_distancia(10, 10, 10, 11), 109.51)
        self.assertIsNone(calcular_distancia(0, 10, 10, 11))
        self.assertIsNone(calcular_distancia("invalid", 10, 10, 11))


class SoftDeleteCascataTest(TestCase):
    """
    Testes para verificar soft delete e cascata de exclusão
    """

    def setUp(self):
        """Configuração inicial para os testes"""
        geocode = patch("accounts.models.pegar_dados_endereco", return_value=None)
        geocode.start()
        self.addCleanup(geocode.stop)

        # Criar categoria e serviço
        self.cat = CategoriaServico.objects.create(nome='Beleza')
        self.servico = Servico.objects.create(nome='Corte', categoria=self.cat)

        # Criar cliente
        self.cliente = User.objects.create(
            username='cliente_test',
            email='cliente@test.com',
            nome_completo='Cliente Teste',
            tipo_usuario='cliente'
        )
        self.cliente.set_password('pass')
        self.cliente.save()
        self.perfil_cliente = ClienteProfile.objects.create(
            user=self.cliente,
            cep='01001000',
            rua='Praça',
            numero_casa='1'
        )

        # Criar prestador
        self.prestador = User.objects.create(
            username='prestador_test',
            email='prestador@test.com',
            nome_completo='Prestador Teste',
            tipo_usuario='prestador'
        )
        self.prestador.set_password('pass')
        self.prestador.save()
        self.perfil_prestador = PrestadorProfile.objects.create(
            user=self.prestador,
            cep='01001000',
            rua='Praça',
            numero_casa='2',
            telefone_publico='11999990000'
        )

        # Criar dados relacionados
        self.portfolio = PortfolioItem.objects.create(
            prestador=self.perfil_prestador,
            descricao='Trabalho Teste'
        )
        self.prestador_servico = PrestadorServicos.objects.create(
            prestador_profile=self.perfil_prestador,
            servico=self.servico
        )
        self.solicitacao = SolicitacaoContato.objects.create(
            cliente=self.cliente,
            prestador=self.prestador,
            servico=self.servico
        )
        self.avaliacao = Avaliacao.objects.create(
            solicitacao_contato=self.solicitacao,
            nota=4,
            comentario='Teste'
        )

    def test_soft_delete_user_marca_is_deleted_true(self):
        """Testa se soft delete marca is_deleted=True"""
        self.prestador.delete()
        
        prestador_recarregado = User.all_objects.get(pk=self.prestador.pk)
        self.assertTrue(prestador_recarregado.is_deleted)
        self.assertIsNotNone(prestador_recarregado.deleted_at)

    def test_soft_delete_usuario_nao_aparece_em_objects(self):
        """Testa se usuário deletado não aparece em objects.all()"""
        self.prestador.delete()
        
        # Deve estar em all_objects (todos os registros)
        self.assertTrue(User.all_objects.filter(pk=self.prestador.pk).exists())
        
        # Não deve estar em objects (apenas ativos)
        self.assertFalse(User.objects.filter(pk=self.prestador.pk).exists())

    def test_cascata_soft_delete_prestador_profile(self):
        """Testa se PrestadorProfile é marcado como deletado"""
        self.prestador.delete()
        
        perfil_recarregado = PrestadorProfile.all_objects.get(pk=self.perfil_prestador.pk)
        self.assertTrue(perfil_recarregado.is_deleted)
        self.assertIsNotNone(perfil_recarregado.deleted_at)

    def test_cascata_soft_delete_portfolio(self):
        """Testa se PortfolioItem é marcado como deletado"""
        self.prestador.delete()
        
        portfolio_recarregado = PortfolioItem.all_objects.get(pk=self.portfolio.pk)
        self.assertTrue(portfolio_recarregado.is_deleted)
        self.assertIsNotNone(portfolio_recarregado.deleted_at)

    def test_cascata_soft_delete_prestador_servicos(self):
        """Testa se PrestadorServicos é marcado como deletado"""
        self.prestador.delete()
        
        ps_recarregado = PrestadorServicos.all_objects.get(pk=self.prestador_servico.pk)
        self.assertTrue(ps_recarregado.is_deleted)
        self.assertIsNotNone(ps_recarregado.deleted_at)

    def test_cascata_soft_delete_solicitacao_contato(self):
        """Testa se SolicitacaoContato é marcada como deletada"""
        self.prestador.delete()
        
        sol_recarregado = SolicitacaoContato.all_objects.get(pk=self.solicitacao.pk)
        self.assertTrue(sol_recarregado.is_deleted)
        self.assertIsNotNone(sol_recarregado.deleted_at)

    def test_cascata_completa(self):
        """Testa se toda a cascata funciona corretamente"""
        # Antes do delete
        self.assertFalse(User.all_objects.get(pk=self.prestador.pk).is_deleted)
        self.assertFalse(PrestadorProfile.all_objects.get(pk=self.perfil_prestador.pk).is_deleted)
        self.assertFalse(PortfolioItem.all_objects.get(pk=self.portfolio.pk).is_deleted)
        self.assertFalse(PrestadorServicos.all_objects.get(pk=self.prestador_servico.pk).is_deleted)
        self.assertFalse(SolicitacaoContato.all_objects.get(pk=self.solicitacao.pk).is_deleted)

        # Executar delete
        self.prestador.delete()

        # Depois do delete - todos devem estar marcados
        self.assertTrue(User.all_objects.get(pk=self.prestador.pk).is_deleted)
        self.assertTrue(PrestadorProfile.all_objects.get(pk=self.perfil_prestador.pk).is_deleted)
        self.assertTrue(PortfolioItem.all_objects.get(pk=self.portfolio.pk).is_deleted)
        self.assertTrue(PrestadorServicos.all_objects.get(pk=self.prestador_servico.pk).is_deleted)
        self.assertTrue(SolicitacaoContato.all_objects.get(pk=self.solicitacao.pk).is_deleted)

    def test_hard_delete_remove_fisicamente(self):
        """Testa se hard_delete remove o registro fisicamente"""
        pk_prestador = self.prestador.pk
        
        # Soft delete primeiro
        self.prestador.delete()
        self.assertTrue(User.all_objects.filter(pk=pk_prestador).exists())
        
        # Depois hard delete
        User.all_objects.get(pk=pk_prestador).hard_delete()
        self.assertFalse(User.all_objects.filter(pk=pk_prestador).exists())

    def test_filtro_objects_exclui_deletados(self):
        """Testa se objects.filter() exclui registros deletados"""
        self.prestador.delete()
        
        # objects não deve retornar
        self.assertEqual(User.objects.filter(pk=self.prestador.pk).count(), 0)
        
        # all_objects deve retornar
        self.assertEqual(User.all_objects.filter(pk=self.prestador.pk).count(), 1)

    def test_portfolio_objects_filtra_deletados(self):
        """Testa se PortfolioItem.objects também filtra deletados"""
        self.prestador.delete()
        
        # objects não deve retornar o portfolio deletado
        self.assertEqual(PortfolioItem.objects.filter(pk=self.portfolio.pk).count(), 0)
        
        # all_objects deve retornar
        self.assertEqual(PortfolioItem.all_objects.filter(pk=self.portfolio.pk).count(), 1)

    def test_cliente_delete_cascata(self):
        """Testa cascata de delete para cliente"""
        self.cliente.delete()
        
        # Cliente deve estar marcado como deletado
        self.assertTrue(User.all_objects.get(pk=self.cliente.pk).is_deleted)
        
        # ClienteProfile deve estar marcado como deletado
        self.assertTrue(ClienteProfile.all_objects.get(pk=self.perfil_cliente.pk).is_deleted)
        
        # SolicitacaoContato (como cliente) deve estar deletada
        self.assertTrue(SolicitacaoContato.all_objects.get(pk=self.solicitacao.pk).is_deleted)

    def test_timestamps_deleted_at_preenchidos(self):
        """Testa se deleted_at é preenchido corretamente"""
        before = timezone.now()
        self.prestador.delete()
        after = timezone.now()
        
        prestador = User.all_objects.get(pk=self.prestador.pk)
        self.assertIsNotNone(prestador.deleted_at)
        self.assertGreaterEqual(prestador.deleted_at, before)
        self.assertLessEqual(prestador.deleted_at, after)
