"""Demo mode (CITYPULSE_DEMO=1): canned agent replies, no AWS needed.

Picks one of a few scripted scenarios from the message (English or Arabic) and
whether a photo was attached, and answers in the selected language with a fresh
report ID, the way the real agent would after calling its tools.
"""

import random
import re
import string
from datetime import date, timedelta

# (scenario, keywords). Checked in order; the first match wins.
SCENARIOS = [
    ("status", ["status", "my report", "track", "follow up", "r-", "حالة", "بلاغي", "متابعة"]),
    ("streetlight", ["streetlight", "street light", "lamp", "light", "إنارة", "انارة", "عمود", "مصباح"]),
    ("waste", ["waste", "garbage", "trash", "bin", "rubbish", "litter", "نفايات", "حاويات", "قمامة"]),
    ("water", ["water", "leak", "pipe", "flood", "تسرب", "مياه", "ماء", "أنبوب"]),
    ("pothole", ["pothole", "hole", "road damage", "crack", "حفرة", "حفر", "الطريق"]),
    ("greeting", ["hi", "hello", "hey", "help", "what can you", "مرحبا", "السلام", "أهلا", "مساعدة"]),
]

DEFAULT_LOCATION = {
    "pothole": ("Al Wasl Road, outside Al Safa School", "شارع الوصل، أمام مدرسة الصفا"),
    "streetlight": ("Jumeirah Beach Road, near Kite Beach", "شارع جميرا، بالقرب من شاطئ كايت"),
    "waste": ("Al Barsha 1, behind Mall of the Emirates", "البرشاء 1، خلف مول الإمارات"),
    "water": ("Al Karama, Street 10b", "الكرامة، الشارع 10ب"),
}

LOCATION_RE = re.compile(r"\b(?:at|on|near|outside|in|by|opposite)\s+(.{3,80})", re.I)
LOCATION_RE_AR = re.compile(r"(?:عند|في|أمام|بالقرب من|قرب|بجانب)\s+(.{3,80})")


def _report_id():
    return f"R-{date.today():%y%m%d}-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=8))


AR_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]


def _due(days, lang="en"):
    d = date.today() + timedelta(days=days)
    return f"{d.day} {AR_MONTHS[d.month - 1]} {d.year}" if lang == "ar" else d.strftime("%d %b %Y")


def _scenario(prompt, has_photo):
    text = (prompt or "").lower()
    for name, words in SCENARIOS:
        if any(re.search(rf"(?<!\w){re.escape(w)}", text) for w in words):
            if name == "greeting" and has_photo:
                return "pothole"
            return name
    return "pothole" if has_photo else "greeting"


def _location(prompt, scenario, lang):
    m = (LOCATION_RE_AR if lang == "ar" else LOCATION_RE).search(prompt or "")
    if m:
        loc = m.group(1).strip().rstrip(".!?،")
        if len(loc) >= 3:
            return loc
    en, ar = DEFAULT_LOCATION.get(scenario, DEFAULT_LOCATION["pothole"])
    return ar if lang == "ar" else en


def reply(prompt, has_photo=False, language="en"):
    lang = "ar" if language == "ar" else "en"
    scenario = _scenario(prompt, has_photo)
    loc = _location(prompt, scenario, lang)
    rid = _report_id()
    photo_en = "I looked at your photo. " if has_photo else ""
    photo_ar = "اطّلعت على الصورة التي أرسلتها. " if has_photo else ""

    if scenario == "pothole":
        near_school = any(w in loc.lower() for w in ("school", "hospital", "clinic", "mosque", "مدرسة", "مستشفى", "عيادة", "مسجد"))
        days = 5 if near_school else 10
        if lang == "ar":
            extra = "ولأنها قريبة من مدرسة، رفعت درجة الخطورة إلى عالية وخفّضت مدة الإصلاح إلى النصف. " if near_school else ""
            return (f"{photo_ar}تبدو المشكلة حفرة عميقة في الطريق، وتشكل خطراً على السيارات والمشاة.\n\n"
                    f"✅ تم تسجيل البلاغ {rid}\n📍 الموقع: {loc}\n⚠️ الخطورة: {'عالية' if near_school else 'متوسطة'}\n"
                    f"🗓️ الإصلاح المتوقع بحلول: {_due(days, 'ar')}\n\n{extra}"
                    "وجدت بلاغاً آخر مفتوحاً عن حفرة على بعد 0.8 كم، فربطته ببلاغك لتسريع المعالجة.\n"
                    "📢 أرسلت تنبيهاً للسكان في المنطقة باللغتين العربية والإنجليزية.")
        extra = "Because it's near a school, I raised the severity to high and halved the repair time. " if near_school else ""
        return (f"{photo_en}This looks like a deep pothole in the road surface. It's a hazard for cars and pedestrians.\n\n"
                f"✅ Report filed: {rid}\n📍 Location: {loc}\n⚠️ Severity: {'High' if near_school else 'Medium'}\n"
                f"🗓️ Expected fix by: {_due(days)}\n\n{extra}"
                "I also found 1 other open pothole report 0.8 km away and linked them so the crew can fix both in one visit.\n"
                "📢 I sent a community safety alert to residents nearby, in English and Arabic.")

    if scenario == "streetlight":
        if lang == "ar":
            return (f"{photo_ar}شكراً لإبلاغك عن عمود الإنارة المعطّل.\n\n✅ تم تسجيل البلاغ {rid}\n📍 الموقع: {loc}\n"
                    f"⚠️ الخطورة: متوسطة\n🗓️ الإصلاح المتوقع بحلول: {_due(3, 'ar')}\n\nلا توجد بلاغات مشابهة قريبة، وسيتواصل فريق الصيانة معك عند الانتهاء.")
        return (f"{photo_en}Thanks for reporting the broken streetlight.\n\n✅ Report filed: {rid}\n📍 Location: {loc}\n"
                f"⚠️ Severity: Medium\n🗓️ Expected fix by: {_due(3)}\n\nThere are no similar reports nearby. You'll get an update when the maintenance team closes it.")

    if scenario == "waste":
        if lang == "ar":
            return (f"{photo_ar}تم رصد حاويات نفايات ممتلئة.\n\n✅ تم تسجيل البلاغ {rid}\n📍 الموقع: {loc}\n⚠️ الخطورة: متوسطة\n"
                    f"🗓️ الجمع المتوقع بحلول: {_due(2, 'ar')}\n\nيوجد بلاغان آخران في نفس الشارع هذا الأسبوع، لذلك طلبت إضافة الموقع إلى جدول الجمع اليومي.")
        return (f"{photo_en}Got it, overflowing waste bins.\n\n✅ Report filed: {rid}\n📍 Location: {loc}\n⚠️ Severity: Medium\n"
                f"🗓️ Expected collection by: {_due(2)}\n\nThere were 2 other reports on the same street this week, so I flagged the spot for the daily collection route.")

    if scenario == "water":
        if lang == "ar":
            return (f"{photo_ar}تسرب المياه يهدر المياه وقد يتلف الطريق، لذلك صنّفته عاجلاً.\n\n✅ تم تسجيل البلاغ {rid}\n📍 الموقع: {loc}\n"
                    f"⚠️ الخطورة: عالية\n🗓️ الإصلاح المتوقع بحلول: {_due(1, 'ar')}\n\n"
                    "📢 أرسلت تنبيهاً للسكان القريبين: «يرجى الحذر، يوجد تسرب مياه وأرضية زلقة في المنطقة. Caution: water leak and slippery ground in this area.»")
        return (f"{photo_en}A water leak wastes water and can damage the road, so I've marked it urgent.\n\n✅ Report filed: {rid}\n📍 Location: {loc}\n"
                f"⚠️ Severity: High\n🗓️ Expected fix by: {_due(1)}\n\n"
                "📢 I sent a community alert: \"Caution: water leak and slippery ground in this area. يرجى الحذر، يوجد تسرب مياه وأرضية زلقة في المنطقة.\"")

    if scenario == "status":
        m = re.search(r"R-\d{6}-[A-Z0-9]{4,8}", prompt or "", re.I)
        old = m.group(0).upper() if m else "R-" + (date.today() - timedelta(days=12)).strftime("%y%m%d") + "-7Q2K9D1M"
        if lang == "ar":
            return (f"📄 البلاغ {old}: حفرة في الطريق، شارع الوصل\n⏱️ مفتوح منذ 12 يوماً، والمدة المحددة للإصلاح 10 أيام.\n\n"
                    "تجاوز البلاغ موعده، لذلك قمت بتصعيده إلى المشرف المختص. الحالة الآن: مُصعَّد 🔺\nسنُبلغك فور إغلاقه.")
        return (f"📄 Report {old}: pothole, Al Wasl Road\n⏱️ Open for 12 days. The resolution target was 10 days.\n\n"
                "It's past its deadline, so I've escalated it to the supervising engineer. Status: ESCALATED 🔺\nYou'll be notified as soon as it's closed.")

    if lang == "ar":
        return ("مرحباً! أنا سيتي بالس، مساعد البلاغات البلدية. يمكنني:\n"
                "• تسجيل بلاغ عن مشكلة في المدينة (حفرة، إنارة معطلة، نفايات، تسرب مياه)\n"
                "• فهم الصورة التي ترسلها لتحديد نوع المشكلة وخطورتها\n• متابعة حالة بلاغاتك وتصعيد المتأخر منها\n\n"
                "صف المشكلة وموقعها، أو أرفق صورة للبدء.")
    return ("Hi! I'm CityPulse, your municipal issue assistant. I can:\n"
            "• File a report about a city problem (pothole, broken streetlight, waste, water leak)\n"
            "• Look at your photo to work out what the problem is and how serious it is\n"
            "• Check on your reports and escalate overdue ones\n\n"
            "Describe the problem and where it is, or attach a photo to get started.")
