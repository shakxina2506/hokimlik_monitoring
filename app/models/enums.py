from enum import StrEnum


class UserRole(StrEnum):
    HOKIM = "hokim"
    DAVLAT_AKA = "davlat_aka"
    ZAM = "zam"
    IJROCHI = "ijrochi"
    ADMIN = "admin"


class RegistrationStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    BLOCKED = "blocked"


class TaskStatus(StrEnum):
    YANGI = "yangi"
    IJRODA = "ijroda"
    ZAM_IMZOSIDA = "zam_imzosida"
    DAVLAT_IMZOSIDA = "davlat_imzosida"
    BAJARILDI = "bajarildi"
    QAYTARILDI = "qaytarildi"
    BEKOR_QILINDI = "bekor_qilindi"


class DelayOwner(StrEnum):
    NONE = "none"
    IJROCHI = "ijrochi"
    ZAM = "zam"
    DAVLAT_AKA = "davlat_aka"


class ChannelSource(StrEnum):
    TELEGRAM_GROUP = "telegram_group"
    TELEGRAM_DM = "telegram_dm"
    TELEGRAM_MINI_APP = "telegram_mini_app"
    WEB_PWA = "web_pwa"
    API = "api"


class SignatureStage(StrEnum):
    ZAM_FIRST = "zam_first"
    DAVLAT_FINAL = "davlat_final"


class ExpectedDocType(StrEnum):
    ANY_FILE = "any_file"
    EXCEL_LIST = "excel_list"
    SIGNED_ACT_PDF = "signed_act_pdf"
    LIVE_PHOTO = "live_photo"
    NO_DOC_REQUIRED = "no_doc_required"