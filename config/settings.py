import os
import sys
from pathlib import Path
from dotenv import load_dotenv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables
load_dotenv(BASE_DIR / ".env")

# Make shared/ importable (especially inside Docker)
shared_path = str(BASE_DIR / "shared")
if shared_path not in sys.path:
    sys.path.insert(0, shared_path)

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/5.0/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.getenv("SECRET_KEY", "django-insecure-default-change-me")
# Keep document encryption independent of session/JWT signing-key rotation.
ENCRYPTION_KEY = os.getenv('ENCRYPTION_KEY', SECRET_KEY)

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = os.getenv("DEBUG", "True") == "True"

# SECURITY WARNING: makes every anonymous visitor a superuser. Demo use only.
DEMO_AUTO_LOGIN = os.getenv("DEMO_AUTO_LOGIN", "False") == "True"

# Allow any host when deploying via tunnel or set via env
_env_hosts = [h.strip().strip("'\"") for h in os.getenv("ALLOWED_HOSTS", "*").split(",") if h.strip()]
ALLOWED_HOSTS = _env_hosts if _env_hosts else ["*"]
if "*" not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.extend([".trycloudflare.com", ".ngrok-free.app", ".ngrok-free.dev"])
    ALLOWED_HOSTS.append("ai")  # the AI service as the web container calls it on the compose network

# Trusted origins for CSRF protection when accessed over HTTPS tunnels
CSRF_TRUSTED_ORIGINS = [
    "https://*.trycloudflare.com",
    "https://*.ngrok-free.app",
    "https://*.ngrok-free.dev",
    "http://127.0.0.1",
    "http://localhost",
]



# Application definition

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Custom Apps
    "contract.contracts.apps.ContractsConfig",
    "ai.ai_extract.apps.AiExtractConfig",
    "contract.accounts.apps.AccountsConfig",
    "ai.analysis.apps.AnalysisConfig",
    "ai.ai_summary.apps.AiSummaryConfig",
    "contract.approvals.apps.ApprovalsConfig",
    "blockchain.ledger.apps.LedgerConfig",
    "contract.administration.apps.AdministrationConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "shared.jwt_middleware.JWTMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "shared.jwt_middleware.JWTUserMiddleware",
    "contract.contracts.middleware.AutoDemoLoginMiddleware",
    "contract.contracts.middleware.UserActionAuditMiddleware",
    "shared.ai_provider.AIProviderMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "frontend"],  # every page: frontend/<topic>/
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# Database
# https://docs.djangoproject.com/en/5.0/ref/settings/#databases

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("DB_NAME", "contract_db"),
        "USER": os.getenv("DB_USER", "postgres"),
        "PASSWORD": os.getenv("DB_PASSWORD", "postgrespassword"),
        "HOST": os.getenv("DB_HOST", "localhost"),
        "PORT": os.getenv("DB_PORT", "5432"),
        "OPTIONS": {
            "sslmode": os.getenv("DB_SSLMODE", "disable"),
            "connect_timeout": max(3, min(20, int(os.getenv("DB_CONNECT_TIMEOUT", "5")))),
        },
    }
}


# Password validation
FABRIC_GATEWAY_URL = os.getenv('FABRIC_GATEWAY_URL', 'http://fabric-gateway:5000')
FABRIC_GATEWAY_TOKEN = os.getenv('FABRIC_GATEWAY_TOKEN', '')
DATABASES['workflow'] = {**DATABASES['default'], 'NAME': os.getenv('WORKFLOW_DB_NAME', 'workflow_db')}

# https://docs.djangoproject.com/en/5.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# Internationalization
# https://docs.djangoproject.com/en/5.0/topics/i18n/

LANGUAGE_CODE = "en-us"

TIME_ZONE = "UTC"

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.0/howto/static-files/

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "frontend"]  # css/js live next to their pages
STATICFILES_FINDERS = ["config.static_finders.FrontendFinder", "django.contrib.staticfiles.finders.AppDirectoriesFinder"]

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

# Default primary key field type
# https://docs.djangoproject.com/en/5.0/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Custom Auth User Model
AUTH_USER_MODEL = "contracts.User"

# Kaggle Qwen AI Extract & Summarize Service
# Points to the kaggle-qwen-service Docker container (or ngrok URL when Kaggle notebook is running)
KAGGLE_QWEN_SERVICE_URL = os.environ.get(
    "KAGGLE_QWEN_SERVICE_URL",
    os.environ.get("KAGGLE_AI_URL", "http://kaggle-qwen-service:8000")
)

# Contract summary (ai.ai_summary, in-process): how long one run may take before another may start over it.
AI_SUMMARY_TIMEOUT = int(os.environ.get("AI_SUMMARY_TIMEOUT", "600"))
# Summarize every uploaded file in the background, independently of the extraction pipeline.
AI_SUMMARY_AUTO = os.environ.get("AI_SUMMARY_AUTO", "0") == "1"
# 1 = a separate `retry_summaries --watch` process runs the summaries; the web process only marks them as queued.
# 0 (local runs without that worker) = the web process starts a background thread itself.
AI_SUMMARY_WORKER = os.environ.get("AI_SUMMARY_WORKER", "0") == "1"
# Model calls one account may start per minute through the summary endpoints (0 = no limit).
AI_SUMMARY_RATE_PER_MINUTE = int(os.environ.get("AI_SUMMARY_RATE_PER_MINUTE", "10"))
# Largest file or pasted text the summary endpoints accept.
AI_SUMMARY_MAX_UPLOAD_MB = int(os.environ.get("AI_SUMMARY_MAX_UPLOAD_MB", "25"))
AI_SUMMARY_MAX_TEXT_CHARS = int(os.environ.get("AI_SUMMARY_MAX_TEXT_CHARS", "500000"))

# Largest single contract file accepted on upload (photos joined into a PDF have their own per-page limit).
# Capped at the summary reader's SUMMARY_MAX_FILE_MB (25) in page_images_service.max_document_bytes.
CONTRACT_UPLOAD_MAX_MB = int(os.environ.get("CONTRACT_UPLOAD_MAX_MB", "25"))

VLLM_BASE_URL = os.environ.get("VLLM_BASE_URL", "")
VLLM_API_KEY = os.environ.get("VLLM_API_KEY", "")
A3_RELATED_PASSAGES_ENABLED = os.environ.get('A3_RELATED_PASSAGES_ENABLED','True').lower()=='true'
# LLM review of entities (entity_review_service): keep/drop, role, refers_to.
A3_ENTITY_REVIEW_ENABLED = os.environ.get('A3_ENTITY_REVIEW_ENABLED','True').lower()=='true'
A3_DOCUMENT_REFERENCES_ENABLED = os.environ.get('A3_DOCUMENT_REFERENCES_ENABLED','True').lower()=='true'
# Described references ("điều khoản giao hàng") linked "điều kiện", "điều lệ" and "một phần" on two codes; off by default.
A3_DESCRIBED_REFERENCES_ENABLED = os.environ.get('A3_DESCRIBED_REFERENCES_ENABLED','False').lower()=='true'
# Citation edges between documents of one company, rebuilt both ways whenever a document is extracted.
A3_CROSS_DOCUMENT_LINKS_ENABLED = os.environ.get('A3_CROSS_DOCUMENT_LINKS_ENABLED','True').lower()=='true'
# An uploaded document starts extracting in the background job queue; never under the test runner, where an upload
# must not start a real extraction process.
import sys as _sys
AI_EXTRACT_ON_UPLOAD = (os.environ.get('AI_EXTRACT_ON_UPLOAD','True').lower()=='true'
                        and not (len(_sys.argv) > 1 and _sys.argv[1] == 'test'))
A3_RELATED_PASSAGE_CANDIDATES = int(os.environ.get('A3_RELATED_PASSAGE_CANDIDATES','5'))
A3_RELATED_PASSAGE_LIMIT = int(os.environ.get('A3_RELATED_PASSAGE_LIMIT','2'))
A3_RELATED_PASSAGE_MIN_LOGIT = float(os.environ.get('A3_RELATED_PASSAGE_MIN_LOGIT','0'))
QWEN_MODEL_ID = os.environ.get("QWEN_MODEL_ID", "Qwen/Qwen2.5-VL-7B-Instruct-AWQ")
# False for a text-only model (e.g. Qwen3-14B-AWQ): page images are then not sent with questions.
QWEN_ACCEPTS_IMAGES = os.environ.get("QWEN_ACCEPTS_IMAGES", "True").lower() == "true"
# 0 = greedy decoding: repeated runs on the same input agree (the serving batch can still shift a token rarely).
QWEN_TEMPERATURE = float(os.environ.get("QWEN_TEMPERATURE", "0"))
# The served name of a LoRA adapter trained for contract risk reading (training/risk_skill); empty = the base model.
QWEN_RISK_MODEL_ID = os.environ.get("QWEN_RISK_MODEL_ID", "")
# The AI service (container riskdl_ai) runs the model calls and the background jobs. The web container sets
# AI_SERVICE_URL and hands that work to it; the AI container itself runs with AI_SERVICE_ROLE=ai.
# Tests run every call in their own process.
AI_SERVICE_URL = "" if (len(_sys.argv) > 1 and _sys.argv[1] == "test") else os.environ.get("AI_SERVICE_URL", "").rstrip("/")
AI_SERVICE_ROLE = os.environ.get("AI_SERVICE_ROLE", "web")
AI_SERVICE_TOKEN = os.environ.get("AI_SERVICE_TOKEN", "")
AI_SERVICE_TIMEOUT = max(30, int(os.environ.get("AI_SERVICE_TIMEOUT", "900")))
# The blockchain service keeps the ledger book (what Fabric confirmed) and issues users' certificates.
BLOCKCHAIN_SERVICE_URL = os.environ.get("BLOCKCHAIN_SERVICE_URL", "http://blockchain-service:8000")
# Tests never write to the running ledger book (they patch the client where they need it).
LEDGER_BOOK_TOKEN = "" if (len(_sys.argv) > 1 and _sys.argv[1] == "test") else os.environ.get("LEDGER_BOOK_TOKEN", "")
# Output budgets do not change the serving engine's context window. Re-run
# the Kaggle model cell after changing QWEN_MAX_MODEL_LEN there.
# Answers ran 186-455 tokens. At 8192 a repeating answer generated at ~28 tokens/s on the Kaggle T4 until the
# gateway timed out (~150 s) and returned HTTP 500, three times for one question; the length-limit recovery
# ("remove repetition, finish") never ran. 3072 ends within ~110 s, so that recovery takes over instead.
QWEN_ANSWER_MAX_TOKENS = max(256, int(os.environ.get("QWEN_ANSWER_MAX_TOKENS", "3072")))
QWEN_ANSWER_MAX_CLAIMS = max(8, int(os.environ.get("QWEN_ANSWER_MAX_CLAIMS", "96")))
QWEN_REQUEST_TIMEOUT = max(30, int(os.environ.get("QWEN_REQUEST_TIMEOUT", "600")))
QWEN_VERIFY_TIMEOUT = max(30, int(os.environ.get("QWEN_VERIFY_TIMEOUT", "180")))
A2_ANSWER_SOURCE_LIMIT = max(4, int(os.environ.get("A2_ANSWER_SOURCE_LIMIT", "24")))
A2_BATCH_RERANK = os.environ.get('A2_BATCH_RERANK', 'True').lower() == 'true'
A2_TRANSLATE_QUERY = os.environ.get('A2_TRANSLATE_QUERY', 'True').lower() == 'true'
A2_SECTION_CONTEXT_CHARS = int(os.environ.get('A2_SECTION_CONTEXT_CHARS', '12000'))
A2_RERANK_CANDIDATES = int(os.environ.get('A2_RERANK_CANDIDATES', '20'))
A2_MAP_WORKERS = int(os.environ.get('A2_MAP_WORKERS', '2'))
A2_MAP_REDUCE_ENABLED = os.environ.get('A2_MAP_REDUCE_ENABLED', 'False').lower() == 'true'
# Qwen checks each answer paragraph against the passages it cites; unsupported content gets one repair, then
# the answer is replaced by the law itself. On 51 evaluation questions 9 answers were wrong without this check.
A2_VERIFY_CLAIMS = os.environ.get('A2_VERIFY_CLAIMS', 'True').lower() == 'true'
A2_INFERENCE_CACHE_ENABLED = False  # Enable only after cross-request caching is requested.
A2_INFERENCE_CACHE_VERSION = os.environ.get('A2_INFERENCE_CACHE_VERSION', '1')
A2_SOURCES_PER_DOCUMENT = max(2, int(os.environ.get("A2_SOURCES_PER_DOCUMENT", "6")))
QDRANT_URL = os.environ.get("QDRANT_URL", "")
QDRANT_API_KEY = os.environ.get("QDRANT_API_KEY", "")
RAG_INFERENCE_URL = os.environ.get("RAG_INFERENCE_URL", "")
SURYA_PAGE_READ_TIMEOUT = max(0, int(os.environ.get("SURYA_PAGE_READ_TIMEOUT", "0")))
# Who reads body text inside Surya's layout blocks: vietocr (main flow) or surya.
OCR_TEXT_ENGINE = os.environ.get("OCR_TEXT_ENGINE", "auto").lower()
RAG_LOCAL_MODELS = os.environ.get("RAG_LOCAL_MODELS", "False").lower() == "true"
A3_HYBRID_ENABLED = os.environ.get("A3_HYBRID_ENABLED", "True").lower() == "true"

# Workflow Service URL
WORKFLOW_SERVICE_TOKEN = os.environ.get('WORKFLOW_SERVICE_TOKEN', '')
WORKFLOW_SERVICE_URL = os.environ.get(
    "WORKFLOW_SERVICE_URL", "http://localhost:8003"
)

# Authentication Settings
LOGIN_URL = '/login/'



# Structure provider is independent of the Qwen answer-generation model.
A3_ENTITY_PROVIDER = os.environ.get('A3_ENTITY_PROVIDER','gliner')

# Source structure and typed entity mentions are separate inference stages.
A3_GRAPH_ENABLED = os.environ.get("A3_GRAPH_ENABLED", "True").lower() == "true"
A3_KNOWLEDGE_ENABLED = os.environ.get("A3_KNOWLEDGE_ENABLED", "True").lower() == "true"
NEO4J_URI = os.environ.get("NEO4J_URI", "")
NEO4J_USER = os.environ.get("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.environ.get("NEO4J_PASSWORD", "")
NEO4J_DATABASE = os.environ.get("NEO4J_DATABASE", "neo4j")
A3_VISUAL_NEAR_DISTANCE = float(os.environ.get("A3_VISUAL_NEAR_DISTANCE", "80"))

A2_SEARCH_WORKERS = int(os.environ.get("A2_SEARCH_WORKERS", "2"))

QWEN_TOKEN_PREFLIGHT = os.environ.get("QWEN_TOKEN_PREFLIGHT", "True").lower() == "true"
