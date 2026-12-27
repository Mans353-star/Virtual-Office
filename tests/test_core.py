"""اختبارات وحدة للدوال النقية في app.py (بدون تشغيل السيرفر ولا قاعدة البيانات).
القيم المتوقعة مأخوذة من السلوك الفعلي الحالي للكود.
"""
import importlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

app = importlib.import_module("app")


def test_normalize_strips_diacritics_and_unifies_alef():
    assert app.normalize_text("  أَحمدُ  ") == "احمد"
    assert app.normalize_text("إسلام") == "اسلام"


def test_normalize_unifies_ta_marbuta_and_alef_maqsura():
    assert app.normalize_text("مدرسة") == "مدرسه"
    assert app.normalize_text("ى ة") == "ي ه"


def test_normalize_turns_underscore_into_space():
    assert app.normalize_text("الذكاء_الاصطناعي") == "الذكاء الاصطناعي"


def test_make_slug_latin_names():
    assert app.make_slug("Cloud Computing") == "cloud_computing"
    assert app.make_slug("DevOps!") == "devops"


def test_make_slug_arabic_names_fall_back_to_office():
    # ملاحظة معروفة: الأسماء العربية كلها بتاخد "office" كـ slug.
    # العداد في create_office بيضيف _2 و_3 عشان ما يحصلش تكرار.
    assert app.make_slug("الأمن السيبراني") == "office"


def test_parse_json_plain_and_embedded():
    assert app.parse_json('{"a": 1}') == {"a": 1}
    assert app.parse_json('نص قبله {"a": 2} وبعده') == {"a": 2}


def test_parse_json_rejects_non_json():
    try:
        app.parse_json("مش JSON خالص")
    except ValueError:
        return
    raise AssertionError("كان لازم يرفع ValueError")


def test_safe_filename_replaces_unsafe_characters():
    assert app.safe_filename("تقرير 1/2.pdf") == "تقرير-1-2.pdf"


def test_heuristic_profile_detects_coding_low_complexity():
    profile = app.heuristic_profile("اكتب كود بايثون لحساب الضريبة")
    assert profile["type"] == "coding"
    assert profile["complexity"] == "low"
