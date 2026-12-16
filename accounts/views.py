from rest_framework import generics, status
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken
from django.conf import settings
from django.db import IntegrityError, transaction
from google.auth import exceptions as google_auth_exceptions
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token
from .serializers import (
    ClienteRegistrationSerializer, 
    PrestadorRegistrationSerializer, 
    PrestadorProfileEditSerializer,
    ClienteProfileEditSerializer,
    PrestadorListSerializer
)
from .serializers import (
    GoogleAuthErrorSerializer,
    GoogleAuthRequestSerializer,
    GoogleAuthResponseSerializer,
)
from rest_framework_simplejwt.views import TokenObtainPairView
from .serializers import CustomTokenObtainPairSerializer, UserProfileSerializer
from .models import ClienteProfile, PrestadorProfile, User
from .serializers import PrestadorPublicoSerializer
from drf_spectacular.utils import extend_schema
import math

class ClienteRegistrationView(generics.CreateAPIView):
    #Endpoint da API Cliente. Aceita apenas requisições POST.
    serializer_class = ClienteRegistrationSerializer
    permission_classes = [AllowAny]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        
        refresh = RefreshToken.for_user(user)
        
        data = serializer.data
        data['refresh'] = str(refresh)
        data['access'] = str(refresh.access_token)
        data['user_id'] = user.id 
        
        headers = self.get_success_headers(serializer.data)
        return Response(data, status=status.HTTP_201_CREATED, headers=headers)

class PrestadorRegistrationView(generics.CreateAPIView):
    #Endpoint da API Cliente. Aceita apenas requisições POST.
    serializer_class = PrestadorRegistrationSerializer
    permission_classes = [AllowAny]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        
        refresh = RefreshToken.for_user(user)
        
        data = serializer.data
        data['refresh'] = str(refresh)
        data['access'] = str(refresh.access_token)
        data['user_id'] = user.id
        data['profile_id'] = user.perfil_prestador.id
        
        if hasattr(user, 'perfil_prestador'):
            data['profile_id'] = user.perfil_prestador.id
        elif hasattr(user, 'perfil_cliente'):
            data['profile_id'] = user.perfil_cliente.id

        headers = self.get_success_headers(serializer.data)
        return Response(data, status=status.HTTP_201_CREATED, headers=headers)

class CustomTokenObtainPairView(TokenObtainPairView):
    #View personalizada para obtenção de token JWT
    serializer_class = CustomTokenObtainPairSerializer


class GoogleAuthView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [AnonRateThrottle]

    @extend_schema(
        request=GoogleAuthRequestSerializer,
        responses={
            200: GoogleAuthResponseSerializer,
            400: GoogleAuthErrorSerializer,
            401: GoogleAuthErrorSerializer,
            403: GoogleAuthErrorSerializer,
            503: GoogleAuthErrorSerializer,
        },
        description=(
            "Valida um Google Identity Services ID token. Para uma conta nova, "
            "envie tipo_perfil como cliente ou prestador."
        ),
    )
    def post(self, request):
        request_serializer = GoogleAuthRequestSerializer(data=request.data)
        if not request_serializer.is_valid():
            return self._error(
                "O payload enviado é inválido.",
                "invalid_request",
                status.HTTP_400_BAD_REQUEST,
                errors=request_serializer.errors,
            )
        if not settings.GOOGLE_CLIENT_ID:
            return self._error(
                "A autenticação Google não está configurada no servidor.",
                "google_auth_not_configured",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            claims = id_token.verify_oauth2_token(
                request_serializer.validated_data["id_token"],
                GoogleAuthRequest(),
                audience=settings.GOOGLE_CLIENT_ID,
            )
        except google_auth_exceptions.TransportError:
            return self._error(
                "Não foi possível verificar o token com o Google no momento.",
                "google_verification_unavailable",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except (ValueError, google_auth_exceptions.GoogleAuthError):
            return self._error(
                "O ID token do Google é inválido ou expirou.",
                "invalid_google_token",
                status.HTTP_401_UNAUTHORIZED,
            )

        email = claims.get("email")
        subject = claims.get("sub")
        if (
            not isinstance(email, str)
            or not email.strip()
            or not isinstance(subject, str)
            or not subject
            or claims.get("email_verified") is not True
        ):
            return self._error(
                "O Google não forneceu uma identidade com email verificado.",
                "unverified_google_identity",
                status.HTTP_401_UNAUTHORIZED,
            )

        email = email.strip().casefold()
        try:
            user = self._get_or_create_user(
                email=email,
                subject=subject,
                claims=claims,
                tipo_perfil=request_serializer.validated_data.get("tipo_perfil"),
            )
        except GoogleAccountForbidden as exc:
            return self._error(str(exc), exc.code, status.HTTP_403_FORBIDDEN)
        except GoogleProfileTypeRequired:
            return self._error(
                "Informe tipo_perfil como cliente ou prestador para concluir o cadastro.",
                "profile_type_required",
                status.HTTP_400_BAD_REQUEST,
            )

        refresh = RefreshToken.for_user(user)
        profile_id = None
        if user.tipo_usuario == "cliente":
            try:
                profile_id = user.perfil_cliente.pk
            except ClienteProfile.DoesNotExist:
                pass
        elif user.tipo_usuario == "prestador":
            try:
                profile_id = user.perfil_prestador.pk
            except PrestadorProfile.DoesNotExist:
                pass

        response_data = {
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "user_id": user.pk,
            "nome": user.nome_completo,
            "email": user.email,
            "tipo_usuario": user.tipo_usuario,
            "profile_id": profile_id,
        }
        return Response(response_data, status=status.HTTP_200_OK)

    @staticmethod
    def _error(detail, code, response_status, errors=None):
        response_data = {"detail": detail, "code": code}
        if errors is not None:
            response_data["errors"] = errors
        return Response(response_data, status=response_status)

    @staticmethod
    @transaction.atomic
    def _get_or_create_user(email, subject, claims, tipo_perfil):
        user = User.all_objects.select_for_update().filter(google_sub=subject).first()
        if user is None:
            matching_users = list(
                User.all_objects.select_for_update().filter(email__iexact=email)[:2]
            )
            if len(matching_users) > 1:
                raise GoogleAccountForbidden(
                    "Há mais de uma conta com este email; entre em contato com o suporte.",
                    "ambiguous_email",
                )
            user = matching_users[0] if matching_users else None

        if user is not None:
            if user.is_deleted or not user.is_active:
                raise GoogleAccountForbidden(
                    "Esta conta está desativada e não pode entrar com o Google.",
                    "account_disabled",
                )
            if user.google_sub and user.google_sub != subject:
                raise GoogleAccountForbidden(
                    "Esta conta já está vinculada a outra identidade Google.",
                    "google_account_conflict",
                )
            if not user.google_sub:
                user.google_sub = subject
                user.save(update_fields=["google_sub"])
            return user

        if not tipo_perfil:
            raise GoogleProfileTypeRequired

        display_name = claims.get("name")
        if not isinstance(display_name, str) or not display_name.strip():
            display_name = email.split("@", 1)[0]
        display_name = display_name.strip()[:255]

        try:
            with transaction.atomic():
                user = User(
                    username=email,
                    email=email,
                    nome_completo=display_name.strip(),
                    tipo_usuario=tipo_perfil,
                    google_sub=subject,
                )
                user.set_unusable_password()
                user.save()

                if tipo_perfil == "cliente":
                    ClienteProfile.objects.create(
                        user=user,
                        cep="",
                        rua="",
                        numero_casa="",
                    )
                else:
                    PrestadorProfile.objects.create(
                        user=user,
                        cep="",
                        rua="",
                        numero_casa="",
                    )
        except IntegrityError:
            # A concurrent request may have created or linked this identity first.
            user = User.all_objects.select_for_update().filter(google_sub=subject).first()
            if user is None:
                user = User.all_objects.select_for_update().filter(
                    email__iexact=email
                ).first()
            if user is None:
                raise
            if user.is_deleted or not user.is_active:
                raise GoogleAccountForbidden(
                    "Esta conta está desativada e não pode entrar com o Google.",
                    "account_disabled",
                )
            if user.google_sub != subject:
                raise GoogleAccountForbidden(
                    "Esta conta já está vinculada a outra identidade Google.",
                    "google_account_conflict",
                )
            return user

        return user


class GoogleAccountForbidden(Exception):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


class GoogleProfileTypeRequired(Exception):
    pass


# Fórmula matemática para cálculo de distância entre dois pontos (latitude/longitude)
def calcular_distancia(lat1, lon1, lat2, lon2):
    if not lat1 or not lon1 or not lat2 or not lon2:
        return None

    try:
        lat1 = float(lat1)
        lon1 = float(lon1)
        lat2 = float(lat2)
        lon2 = float(lon2)
    except ValueError:
        return None

    R = 6371.0

    lat1_rad = math.radians(lat1)
    lon1_rad = math.radians(lon1)
    lat2_rad = math.radians(lat2)
    lon2_rad = math.radians(lon2)

    dlat = lat2_rad - lat1_rad
    dlon = lon2_rad - lon1_rad

    a = math.sin(dlat / 2)**2 + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(dlon / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    distance = R * c
    return round(distance, 2)

class PrestadorDetailView(generics.RetrieveAPIView):
    queryset = PrestadorProfile.objects.all()
    serializer_class = PrestadorPublicoSerializer
    permission_classes = [AllowAny]
    lookup_field = 'pk' # Busca pelo ID do PrestadorProfile, não do User

class PrestadorListView(generics.ListAPIView):
    """
    
    /api/accounts/prestadores/numero_do_id_do_prestador/

    Filtros:
    ?servico=ID
    ?categoria=ID
    ?possui_material_proprio=true/false
    ?disponibilidade=true/false
    ?atende_fim_de_semana=true/false
    ?melhor_avaliado=true
    ?nota_minima=ID
    ?nome=nome_prestador
    ?nome_servico=nome_servico
    
    ?ordenar_por_distancia=true (latitude/longitude do cliente logado ou na URL)

    """
    serializer_class = PrestadorListSerializer # Serializer otimizado
    permission_classes = [AllowAny]

    def get_queryset(self):
        queryset = PrestadorProfile.objects.all().select_related(
            'user', 'servico', 'servico__categoria'
        ).prefetch_related(
            'portfolioitem_set'
        )

        servico_id = self.request.query_params.get('servico')
        categoria_id = self.request.query_params.get('categoria')
        tem_material = self.request.query_params.get('possui_material_proprio')
        disponibilidade = self.request.query_params.get('disponibilidade')
        fim_de_semana = self.request.query_params.get('atende_fim_de_semana')
        nome = self.request.query_params.get('nome')
        nome_servico = self.request.query_params.get('nome_servico')

        if nome:
            queryset = queryset.filter(user__nome_completo__icontains=nome)

        if nome_servico:
            queryset = queryset.filter(servico__nome__icontains=nome_servico)

        if servico_id:
            queryset = queryset.filter(servico__id=servico_id)

        if categoria_id:
            queryset = queryset.filter(servico__categoria__id=categoria_id)

        if tem_material is not None:
            valor = tem_material.lower() == 'true'
            queryset = queryset.filter(possui_material_proprio=valor)
            
        if disponibilidade is not None:
            valor = disponibilidade.lower() == 'true'
            queryset = queryset.filter(disponibilidade=valor)
            
        if fim_de_semana is not None:
            valor = fim_de_semana.lower() == 'true'
            queryset = queryset.filter(atende_fim_de_semana=valor)
            
        nota_minima = self.request.query_params.get('nota_minima')
        if nota_minima:
             try:
                 nota = float(nota_minima)
                 queryset = queryset.filter(nota_media_cache__gte=nota)
             except ValueError:
                 pass
             
        melhor_avaliado = self.request.query_params.get('melhor_avaliado')
        if melhor_avaliado and melhor_avaliado.lower() == 'true':
            queryset = queryset.order_by('-nota_media_cache')

        return queryset.distinct()
    
    def list(self, request, *args, **kwargs):

        queryset = self.get_queryset()
        
        cliente_lat = request.query_params.get('latitude')
        cliente_lon = request.query_params.get('longitude')

        if not cliente_lat and request.user.is_authenticated and hasattr(request.user, 'perfil_cliente'):
             cliente_lat = request.user.perfil_cliente.latitude
             cliente_lon = request.user.perfil_cliente.longitude

        prestadores_lista = []
        
        for prestador in queryset:
            dist = None
            
            if cliente_lat and cliente_lon and prestador.latitude and prestador.longitude:
                dist = calcular_distancia(
                    cliente_lat, cliente_lon, 
                    prestador.latitude, prestador.longitude
                )
            
            prestador.distancia = dist 
            prestadores_lista.append(prestador)

        ordenar = request.query_params.get('ordenar_por_distancia')

        if ordenar == 'true' and cliente_lat and cliente_lon:
            prestadores_lista.sort(key=lambda x: x.distancia if x.distancia is not None else float('inf'))

        page = self.paginate_queryset(prestadores_lista)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(prestadores_lista, many=True)
        return Response(serializer.data)

class PrestadorProfileEditView(generics.RetrieveUpdateAPIView):
    serializer_class = PrestadorProfileEditSerializer
    permission_classes = [IsAuthenticated]
    
    def get_object(self):
        return self.request.user.perfil_prestador

class ClienteProfileEditView(generics.RetrieveUpdateAPIView):
    serializer_class = ClienteProfileEditSerializer
    permission_classes = [IsAuthenticated]
    
    def get_object(self):
        return self.request.user.perfil_cliente

class UserProfileView(generics.RetrieveUpdateAPIView):
    serializer_class = UserProfileSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self):
        return self.request.user

class FavoritoManageView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=PrestadorPublicoSerializer(many=True))
    def get(self, request):
        if not hasattr(request.user, 'perfil_cliente'):
             return Response({"detail": "Apenas clientes podem ter favoritos."}, status=status.HTTP_403_FORBIDDEN)
        
        favoritos = request.user.perfil_cliente.favoritos.all()
        serializer = PrestadorPublicoSerializer(favoritos, many=True)
        return Response(serializer.data)

    @extend_schema(request=None, responses={200: dict, 201: dict})
    def post(self, request):
        if not hasattr(request.user, 'perfil_cliente'):
             return Response({"detail": "Apenas clientes podem adicionar favoritos."}, status=status.HTTP_403_FORBIDDEN)
             
        prestador_id = request.data.get('prestador_id')
        if not prestador_id:
            return Response({"detail": "ID do prestador não fornecido."}, status=status.HTTP_400_BAD_REQUEST)
            
        try:
            prestador = PrestadorProfile.objects.get(id=prestador_id)
        except PrestadorProfile.DoesNotExist:
            return Response({"detail": "Prestador não encontrado."}, status=status.HTTP_404_NOT_FOUND)
            
        cliente_profile = request.user.perfil_cliente
        
        if prestador in cliente_profile.favoritos.all():
            cliente_profile.favoritos.remove(prestador)
            return Response({"detail": "Prestador removido dos favoritos.", "favoritado": False}, status=status.HTTP_200_OK)
        else:
            cliente_profile.favoritos.add(prestador)
            return Response({"detail": "Prestador adicionado aos favoritos.", "favoritado": True}, status=status.HTTP_201_CREATED)
