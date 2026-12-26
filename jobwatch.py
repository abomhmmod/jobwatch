# -*- coding: utf-8 -*-
"""
JobWatch · مراقب الوظائف — إعلانات التوظيف الحكوميّ التي تشمل حماة، إلى بوت تيليغرام.

  python jobwatch.py              فحص (يشغّله GitHub Actions؛ انظر .github/workflows/jobwatch.yml)
  python jobwatch.py --test       رسالة تجريبية إلى البوت
"""
import email.utils, hashlib, html, io, json, logging, os, re, sys, time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

import ai

BASE = Path(__file__).resolve().parent
CFG_PATH, STATE_PATH = BASE / 'config.json', BASE / 'state.json'
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                    '(KHTML, like Gecko) Chrome/130.0 Safari/537.36 Edg/130.0'}
_handlers = [logging.FileHandler(BASE / 'jobwatch.log', encoding='utf-8', delay=True)]
if sys.stderr is not None:  # pythonw على ويندوز بلا stderr؛ وعلى الخادم يظهر السجلّ في سجلّات التشغيل
    _handlers.append(logging.StreamHandler(sys.stderr))
logging.basicConfig(level=logging.INFO, handlers=_handlers, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('jobwatch')
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass


# ------------------------------------------------------------------ تطبيع النصّ العربيّ
DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')


def norm(t):
    t = (t or '').translate(DIGITS)
    t = re.sub('[\u064B-\u0652\u0670\u0640\u200b-\u200f\u202a-\u202e\u2066-\u2069]', '', t)
    # PyPDF2 يقلب لام ألف: «األوىل» ← «الأولى»
    t = t.replace('األ', 'الأ').replace('اإل', 'الإ').replace('اآل', 'الآ').replace('اال', 'الا')
    t = re.sub('[إأآٱ]', 'ا', t)
    t = t.replace('ى', 'ي').replace('ة', 'ه').replace('ؤ', 'و').replace('ئ', 'ي')
    return re.sub(r'\s+', ' ', t).strip()


def R(p):
    return re.compile(norm(p))


# أسماء المحافظة وبلداتها كلماتٍ تامّة، وقد تسبقها «و» و«ب» و«ل»: فلا تُحسب «حماها» ولا «تصوران» ولا «حماه الله»،
# ولا «السلمية» وصفًا (إلّا بعد «مدينة» ونحوها). والوصل بـ«_» في الوسوم (#محافظة_حماة) حدٌّ بين كلمتين.
HAMA = R(r'(?<![^\W_])(و|ف)?(ب|ل|ك)?((حماة|حماه)(?! (الله|الوطن|الديار|الأقصى|الحق|المستقبل|الثورة|الحمى))'
         r'|سلمية|مصياف|السقيلبية|محردة|صوران|طيبة الإمام|كفرزيتا|اللطامنة)(?![^\W_])'
         r'|(مدينة|منطقة|ناحية|بلدية|مجلس مدينة|مشفى|مستشفى|مجمع|تربية)[ _]السلمية(?![^\W_])')
# وفي ملفّات الشواغر تلتصق الكلمات أحيانًا («محافظةحماة»)، فلا تُشترط فيها حدود الكلمة
HAMA_PDF = R(r'(حماة|حماه)(?! (الله|الوطن))|سلمية|مصياف|السقيلبية|محردة|صوران|طيبة الإمام|كفرزيتا|اللطامنة')
# «مستخدم/مستخدمين» وظيفةً، لا «اسم المستخدم» ولا «الطريقة المستخدمة» في تعليمات التقديم.
LOW = R(r'عامل نظافة|عمال نظافة|عامل خدمات|عامل خدمة|سائق|سائقين|حارس|حراس|حرس منشآت|(?<!اسم )(?<!اسم ال)مستخدم(ين)?(?!\w)'
        r'|عتالة|الفئة الرابعة|الفئة الخامسة')
# وظيفةٌ في بوّابة تطلب شهادةً دون الثانويّة (لا تُقرأ في المنشورات، ففيها فئاتٌ كثيرة معًا)
BASIC = R(r'شهادة التعليم الأساسي|الشهادة الإعدادية|إعدادية|\(تاسع\)|يجيد القراءة')
UNI = R(r'إجازة جامعية|إجازة في|جامعي|الفئة الأولى|ماجستير|دكتوراه|دبلوم دراسات عليا|مدرس|معلم')
# «في مختلف المحافظات السورية» وصفٌ عامّ في ذيل الأخبار، لا يعني أنّ الإعلان يشمل كلّ المحافظات.
ALL_GOV = R(r'(جميع|كافة|كل) ال?محافظات|(?<!مختلف )(?<!عدد من )(?<!بعض )المحافظات (كافة|السورية|جميعها)|جميع أنحاء')
OTHER_GOV = R(r'دمشق|حمص|حلب|إدلب|اللاذقية|طرطوس|القنيطرة|درعا|السويداء|دير الزور|الحسكة|الرقة')
# «فرص عمل» عبارة تتردّد في الأخبار والتقارير، فلا تكفي وحدها: تحتاج إلى طريقة تقديم (APPLY).
WEAK_JOB = R(r'فرص عمل|فرصة عمل|فرصة وظيفية')
JOB = R(r'شواغر|شاغر|طلبات التوظيف|باب التعاقد|باب التوظيف|للتعاقد مع|التعاقد مع'
        r'|حاجتها (إلى|ل)ـ? ?(موظف|عامل|مدرس|معلم|حملة|خريج|كوادر|اختصاص)')
# «التقدّم المحقَّق/نحو…» في الأخبار إنجازٌ لا تقديمُ طلب (خبر سانا 2637336: «فرص عمل» + «التقدم المحقق» مرّ إعلانًا).
APPLY = R(r'(?<!\w)التقدم(?! (المحقق|الحاصل|الملموس|الكبير|الملحوظ|العلمي|التقني|الاقتصادي|نحو))|التقديم|تقديم الطلبات|طلب التوظيف|الراغبين|رابط|مراجعة|استقبال الطلبات|بطاقة الشاغر')
ANNOUNCE = R(r'تعلن|يعلن|أعلنت|أعلن|إعلان|تدعو|يدعو|دعت')
CONTEST, CONTEST_CTX = R(r'مسابقة'), R(r'لشغل|لتعيين|للتعاقد|لاختيار|الفئة')
EXCLUDE = R(r'أسماء الناجحين|أسماء المقبولين|نتائج|مناقصة|عروض أسعار|استدراج عروض|تطوعي|تطوعية|مزاد|استئجار'
            # القبول الجامعيّ: «مفاضلة ملء الشواغر» مقاعدُ طلّاب لا وظائف. («المفاضلة بين المتقدّمين» في إعلان وظيفة لا تُستثنى.)
            r'|مفاضل(ة|ات) (ملء|ال?قبول|ال?دراسات|التعليم|السنة التحضيرية|العامة|الموحدة)|القبول الجامعي'
            r'|شواغر (ال|لل)?(طلاب|قبول)')
GOV = R(r'وزارة|مديرية|محافظة|جامعة|التنمية الإدارية|المؤسسة العامة|الهيئة العامة|مجلس مدينة'
        r'|الجهات العامة|الشركة العامة|المصرف|الأمانة العامة|ديوان')
PRIVATE = R(r'منظمة|جمعية|مؤسسة خيرية|الرابطة|شركة (?!العامة)|مركز تجميل|مطعم|مدارس? خاصة|معهد خاص|صيدلية|عيادة')
STRONG_GOV = R(r'وزارة|التنمية الإدارية|الأمانة العامة|مديرية (ال)?تربية|جامعة حماة|الهيئة العامة|المؤسسة العامة'
               r'|مديرية \S+( \S+)? (في|ب)\s?حماة|محافظة حماة تعلن|تعلن محافظة حماة')
QUAL = [norm(x).replace(' ', '') for x in (
    'لغة عربية', 'اللغة العربية', 'آداب', 'علوم إنسانية', 'أي اختصاص', 'كافة الاختصاصات',
    'جميع الاختصاصات', 'كافة التخصصات', 'جميع التخصصات', 'تأهيل تربوي', 'تربية', 'معلم صف',
    'إعلام', 'ترجمة', 'لسانيات', 'تدقيق لغوي')]
TITLE_CUT = re.compile(r'\s(?:دمشق|ريف|حمص|حما[ةه]|حلب|[إا]دلب|اللاذقي[ةه]|طرطوس|القنيطر[ةه]|درعا'
                       r'|السويداء|دير الزور|الحسك[ةه]|الرق[ةه]|جميع|كاف[ةه]|الفئ[ةه])')
SCOPE_AR = {'hama': 'حماة', 'all': 'جميع المحافظات (ومنها حماة)', 'unknown': 'لم تُذكر المحافظة في النصّ',
            'pdf': 'حماة في ملفّ الشواغر (والنصّ يذكر محافظات أخرى)'}
# «دمشق في 9/11/2026» في رأس الكتب الرسميّة مكانُ صدورها، لا مكانُ العمل.
DATELINE = R(r'دمشق ?(في)? ?:? ?\d{1,4} ?[/\-.]')


def scope(t):
    t = DATELINE.sub(' ', t)
    if HAMA.search(t):
        return 'hama'
    if ALL_GOV.search(t):
        return 'all'
    return 'other' if OTHER_GOV.search(t) else 'unknown'


def is_job(t):
    if EXCLUDE.search(t):
        return False
    if JOB.search(t):
        return bool(APPLY.search(t) or ANNOUNCE.search(t))
    if WEAK_JOB.search(t):
        return bool(APPLY.search(t))
    return bool(CONTEST.search(t) and CONTEST_CTX.search(t) and ANNOUNCE.search(t) and APPLY.search(t))


def is_gov(t):
    return bool(STRONG_GOV.search(t)) or (bool(GOV.search(t)) and not PRIVATE.search(t))


def kind(t):
    k = []
    if re.search(norm('تعاقد|التعاقد|عقود? سنوي|عقد سنوي'), t):
        k.append('تعاقد')
    if re.search(norm('تعيين|تثبيت|على الملاك'), t):
        k.append('تعيين')
    return ' / '.join(k) or 'غير مذكور'


# ------------------------------------------------------------------ آخر موعد للتقديم
MONTHS = {norm(k): v for k, v in {
    'كانون الثاني': 1, 'يناير': 1, 'شباط': 2, 'فبراير': 2, 'آذار': 3, 'مارس': 3, 'نيسان': 4,
    'أبريل': 4, 'إبريل': 4, 'أيار': 5, 'مايو': 5, 'حزيران': 6, 'يونيو': 6, 'تموز': 7, 'يوليو': 7,
    'آب': 8, 'أغسطس': 8, 'أيلول': 9, 'سبتمبر': 9, 'تشرين الأول': 10, 'أكتوبر': 10,
    'تشرين الثاني': 11, 'نوفمبر': 11, 'كانون الأول': 12, 'ديسمبر': 12}.items()}
MONTH_RE = '|'.join(sorted(map(re.escape, MONTHS), key=len, reverse=True))
DL_ANCHOR = R(r'آخر موعد|لغاية|حتى تاريخ|ينتهي التقديم|موعد أقصاه|حتى نهاية دوام|تمديد')


def mkdate(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def anchored_date(s):
    """أوّل تاريخ في المقطع الذي يلي عبارة الموعد."""
    d = re.search(r'(\d{1,2})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{4})', s)
    if d:
        return mkdate(int(d[3]), int(d[2]), int(d[1]))
    d = re.search(r'(\d{4})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{1,2})', s)
    if d:
        return mkdate(int(d[1]), int(d[2]), int(d[3]))
    d = re.search(rf'(\d{{1,2}})\s+({MONTH_RE})\s+(\d{{4}})', s)
    if d:
        return mkdate(int(d[3]), MONTHS[d[2]], int(d[1]))
    return None


def deadline(t):
    """أحدث التواريخ التي تلي عبارات الموعد: إعلان التمديد يذكر الموعد القديم ثمّ الجديد."""
    dates = [anchored_date(t[m.end(): m.end() + 90]) for m in DL_ANCHOR.finditer(t)]
    return max((d for d in dates if d), default=None)


def expired(dl, dt):
    """انتهى باب التقديم: مضى موعده، أو لا موعد معروفًا له ونُشر قبل أكثر من 14 يومًا."""
    if dl:
        return dl < date.today()
    return bool(dt and dt < datetime.now(timezone.utc) - timedelta(days=14))


# ------------------------------------------------------------------ المصادر: تيليغرام
def tg_page(channel, q=None, before=None):
    params = {k: v for k, v in (('q', q), ('before', before)) if v}
    r = requests.get(f'https://t.me/s/{channel}', params=params, headers=UA, timeout=40)
    r.raise_for_status()
    found = BeautifulSoup(r.text, 'html.parser').select('div.tgme_widget_message')
    # القناة المغلقة أو التي حُجب عرضها على الويب تُحوَّل إلى t.me/<اسمها> بلا منشورات: مصدرٌ متعطّل، لا «لا جديد».
    # (وصفحة البحث q قد تخلو حقًّا، والصفحة الأقدم before آخرُ القناة.)
    if '/s/' not in r.url or not (found or q or before):
        raise ValueError('القناة لا تُعرض على الويب: أُغلقت أو تغيّر اسمها')
    out = []
    for m in found:
        post, tx = m.get('data-post') or '', m.select_one('.tgme_widget_message_text')
        # صور المنشور: يقرؤها الحَكَم مع نصّه، فتفاصيل كثيرٍ من الإعلانات في صورتها وحدها
        images = [u[1] for u in (re.search(r"url\('([^']+)'\)", p.get('style', ''))
                                 for p in m.select('.tgme_widget_message_photo_wrap')) if u]
        if not post or not (tx or images):
            continue
        tm = m.select_one('a.tgme_widget_message_date time[datetime]') or m.select_one('time[datetime]')
        it = {'id': 'tg:' + post, 'text': tx.get_text('\n') if tx else '', 'url': 'https://t.me/' + post,
              'date': datetime.fromisoformat(tm['datetime']) if tm else None,
              'links': [a.get('href', '') for a in tx.select('a[href]')] if tx else [], 'images': images}
        if not tx:
            it['key'] = post  # بلا نصّ تتطابق البصمات كلّها، فيكون المنشور نفسه بصمته
        out.append(it)
    return out


# كلّ دالّة جمع تأخذ: المصدر، وأقدم تاريخ يُجمع، وseen (ما عولج من قبل، فتستطيع أن تتخطّى العمل عليه).
def collect_tg(src, cutoff, seen=frozenset()):
    """src['newest']: تاريخ آخر منشورٍ في القناة، ولو كان أقدم من cutoff (انظر note_silent)."""
    items, before = [], None
    for _ in range(src.get('max_pages', 6)):
        page = tg_page(src['channel'], src.get('query'), before)
        if not page:
            break
        items += page
        dates = [i['date'] for i in page if i['date']]
        if before is None and not src.get('query'):
            src['newest'] = max(dates, default=None)
        if dates and min(dates) < cutoff:
            break
        before = min(int(i['id'].rsplit('/', 1)[1]) for i in page)
        time.sleep(1.5)
    return [i for i in items if not i['date'] or i['date'] >= cutoff]


# ------------------------------------------------------------------ المصادر: RSS (سانا، الفداء)
CONTENT_NS = '{http://purl.org/rss/1.0/modules/content/}encoded'


def _rss_tag(block, name):
    m = re.search(rf'<{name}(?:\s[^>]*)?>(.*?)</{name}>', block, re.S)
    v = (m.group(1) if m else '').strip()
    return re.sub(r'^<!\[CDATA\[|\]\]>$', '', v).strip()


def collect_rss(src, cutoff, seen=frozenset()):
    r = requests.get(src['url'], headers=UA, timeout=40)
    r.raise_for_status()
    if b'<channel' not in r.content:        # صفحةٌ لا خلاصة (والخلاصة الخالية من العناصر صحيحة: بحثٌ بلا نتائج)
        raise ValueError('الردّ ليس خلاصة RSS')
    out = []
    for blk in re.findall(r'<item\b.*?</item>', r.content.decode('utf-8', 'replace'), re.S):
        title, link = html.unescape(_rss_tag(blk, 'title')), html.unescape(_rss_tag(blk, 'link'))
        pd = _rss_tag(blk, 'pubDate')
        dt = email.utils.parsedate_to_datetime(pd) if pd else None
        if dt and dt < cutoff:
            continue
        soup = BeautifulSoup(_rss_tag(blk, 'content:encoded') or html.unescape(_rss_tag(blk, 'description')), 'html.parser')
        text = soup.get_text('\n')
        links = [a.get('href', '') for a in soup.select('a[href]')] + re.findall(r'https?://\S+', text)
        # صفحة الإعلانات تُقسم إعلانًا إعلانًا، إلّا صفحةً عولجت كاملةً من قبل (فلا تتكرّر إعلاناتها).
        if src.get('split_ads') and 'اعلانات' in norm(title) and 'rss:' + link not in seen:
            blocks, cur = [], []
            for p in soup.find_all('p'):
                pt = p.get_text(' ', strip=True)
                if norm(pt) == 'اعلان':
                    if cur:
                        blocks.append('\n'.join(cur))
                    cur = []
                elif pt:
                    cur.append(pt)
            if cur:
                blocks.append('\n'.join(cur))
            for b in blocks:
                out.append({'id': f'rss:{link}#{sha(b)}', 'text': b, 'date': dt, 'url': link,
                            'links': re.findall(r'https?://\S+', b)})
        else:
            out.append({'id': 'rss:' + link, 'text': title + '\n' + text, 'date': dt, 'url': link,
                        'links': links})
    return out


def sha(t):
    """معرّف قطعة من صفحة إعلانات (من أوّل النصّ؛ لا يُغيَّر حتّى لا تتغيّر معرّفات ما حُفظ)."""
    return hashlib.sha1(norm(t)[:400].encode('utf-8')).hexdigest()[:12]


def fingerprint(t):
    """بصمة النصّ كلّه بلا روابط ولا وسوم ولا رموز: نسخ الإعلان نفسه في المصادر تتطابق،
    والإعلانان اللذان يبدآن بالديباجة نفسها ويختلفان بعدها لا يتطابقان."""
    body = re.sub(r'https?://\S+|#\S+', ' ', norm(t))
    return hashlib.sha1(re.sub(r'[\W_]+', '', body).encode('utf-8')).hexdigest()[:12]


# رمز الشاغر في منصّة وزارة التنمية الإداريّة، ورقم مجموعة الإعلان فيها: يعرّفان الوظيفة والإعلان نفسيهما في كلّ المصادر
VACANCY, GROUP = re.compile(r'(?<![A-Za-z0-9])MD\d{8}(?!\d)'), re.compile(r'[?&]group=(\d{6,})')
EXTENDED = R(r'تمديد(?!ات)|يمدد|تمدد')


def marks_of(it):
    """(رموز الشواغر، أرقام المجموعات) في نصّ الإعلان وروابطه."""
    t = ' '.join([it['text'], it.get('url') or '', *it.get('links', ())])
    return set(VACANCY.findall(t)), {'group' + g for g in GROUP.findall(t)}


# ------------------------------------------------------------------ المصادر: بوابة التوظيف (tawzeefportal)
TZ_API = 'https://api.tawzeefportal.com/api/Seeker/Job/'
TZ_H = dict(UA, **{'Accept-Language': 'ar', 'TenantId': '1'})
GOV_CO = R(r'وزارة|الهيئات والمؤسسات العامة|حكوم|محافظة|مديرية|جامعة|بلدية|مجلس مدينة|الجهات العامة')
GOV_IND = {'الخدمات الحكومية', 'الإدارة المحلية والمجالس البلدية'}


def collect_tawzeef(src, cutoff, seen=frozenset()):
    r = requests.get(TZ_API + 'List', params={'stateId': src.get('state_id', 14), 'page': 0,
                                              'pageLength': 60}, headers=TZ_H, timeout=40)
    r.raise_for_status()
    out = []
    for it in r.json()['result']['items']:
        co = (it.get('company') or {}).get('companyName') or ''
        ind = (it.get('industry') or {}).get('name') or ''
        if not (GOV_CO.search(norm(co)) or ind in GOV_IND):
            continue
        exp = (it.get('expiresAt') or '')[:10]
        if exp and date.fromisoformat(exp) < date.today():
            continue
        if f"tz:{it['id']}" in seen:
            # عولج من قبل: يكفي معرّفه (ليُعرف أنّه ما زال منشورًا) بلا طلب تفاصيله
            out.append({'id': f"tz:{it['id']}", 'text': '', 'url': '', 'date': None, 'links': []})
            continue
        partial = False
        try:
            r = requests.get(TZ_API + 'Details', params={'id': it['id']}, headers=TZ_H, timeout=40)
            r.raise_for_status()
            d = r.json()['result']
            d.get
        except Exception as e:      # تُعاد في الفحوص التالية، ثمّ تُرسل بما في القائمة (انظر consider)
            log.warning('tawzeef details %s: %s', it['id'], type(e).__name__)
            d, partial = it, True
        desc = BeautifulSoup(d.get('description') or '', 'html.parser').get_text('\n').strip()
        req = BeautifulSoup(d.get('requirements') or '', 'html.parser').get_text('\n').strip()
        text = f"{it['title']} — {co}\n{desc}\n{req}".strip()
        ns = norm(text).replace(' ', '')
        hits = ('اجازه' in ns or 'جامعي' in ns) and any(q in ns for q in QUAL)
        pub = it.get('publishedAt')
        out.append({'id': f"tz:{it['id']}", 'text': text, 'url': f"https://www.tawzeefportal.com/jobs/{it['slug']}",
                    'date': datetime.fromisoformat(pub.replace('Z', '+00:00')) if pub else None, 'links': [],
                    'partial': partial, 'ad': (it['title'], co),
                    'direct': {'scope': 'hama', 'deadline': date.fromisoformat(exp) if exp else deadline(norm(text)),
                               'hint': '🎯 قد يناسب شهادتك' if hits else None, 'kind': kind(norm(text))}})
        time.sleep(0.8)
    return out


# ------------------------------------------------------------------ المصادر: صفحة وظائف، بطاقةٌ لكلّ وظيفة
# عدّاد البطاقة: «ينتهي التقديم اليوم»، «... غدًا»، «... خلال 11 يومًا».
PAGE_LEFT = R(r'ينتهي التقديم (اليوم|غدا|بعد غد|خلال (?:يومين|يوم|(\d+) (?:يوم|أيام)))')
PAGE_LABEL = R(r'^عرض التفاصيل$')              # نصّ الزرّ في البطاقة، لا يُكتب في الرسالة
LEGACY_PAGE = re.compile(r'page:[0-9a-f]{12}')  # بصمة الصفحة كلّها، كما كانت تُسجَّل قبل 2026-12-10


def page_root(doc):
    """الصفحة كما يقرؤها الزائر: ما في <main> (وإلّا <body>)، بلا سكربتات ولا أنماط ولا قوالب،
    فعبارة «لا توجد وظائف» التي تحملها ترجمات السكربت لا تُحسب إلّا إن ظهرت في الصفحة نفسها."""
    soup = BeautifulSoup(doc, 'html.parser')
    for t in soup(['script', 'style', 'noscript', 'template']):
        t.decompose()
    return soup.select_one('main') or soup.body or soup


def page_deadline(line, today=None):
    """آخر موعد من عدّاد البطاقة، أو None إن لم يُفهم. الصفحة تعدّ الأيّام بتاريخ UTC."""
    m = PAGE_LEFT.search(norm(line))
    if not m:
        return None
    days = int(m[2]) if m[2] else {'اليوم': 0, 'غدا': 1, 'بعد غد': 2, 'خلال يومين': 2, 'خلال يوم': 1}[m[1]]
    return (today or datetime.now(timezone.utc).date()) + timedelta(days=days)


def page_jobs(doc, src, seen=frozenset(), today=None):
    """بطاقات الوظائف في الصفحة: لكلّ وظيفة رابطها (job_link)، ومعرّفها «pagejob:رابطها»، فلا تُرسل إلّا مرّة.

    كانت الصفحة كلّها ببصمة واحدة، فتكرّر التنبيه نفسه بلا وظيفة جديدة (19 مرّة بين 2 و8/12/2026): الصفحة تبدّل
    ترتيب المؤهّلات والجهات داخل البطاقة من طلبٍ إلى آخر («إجازة جامعيّة، ماجستير» ثمّ «ماجستير، إجازة جامعيّة»).
    الترحيل: أوّل فحص يجد البصمة القديمة في الحالة يسجّل ما في الصفحة بلا رسائل (seed)، فقد نُبّه إليه من قبل.
    والعلامة «pagejobs:رابط الصفحة» تُسجَّل في ذلك الفحص، فما يظهر بعدها جديدٌ يُرسل."""
    root = page_root(doc)
    stub = lambda i, **k: dict({'id': i, 'text': '', 'url': '', 'date': None, 'links': []}, **k)
    mark = 'pagejobs:' + src['url']
    migrating = mark not in seen and any(LEGACY_PAGE.fullmatch(x) for x in seen)
    out, link, cards = [stub(mark, seed=True)], re.compile(src['job_link']), {}
    for a in root.select('a[href]'):
        if link.search(a['href']):
            lines = [l.strip() for l in a.get_text('\n').splitlines() if l.strip()]
            url = urljoin(src['url'], a['href'])
            if len(lines) > len(cards.get(url, ())):  # للوظيفة أكثر من رابط؟ أوفاها نصًّا بطاقتُها
                cards[url] = lines
    if not cards:
        if norm(src['empty_marker']) in norm(root.get_text('\n')):
            return out
        raise ValueError('لا روابط وظائف في الصفحة ولا عبارة «لا توجد وظائف»: تغيّر شكلها')
    for url, lines in cards.items():
        uid = 'pagejob:' + url
        if uid in seen or migrating:
            out.append(stub(uid, seed=migrating))  # ما زالت منشورة
            continue
        dl = next((d for d in (page_deadline(l, today) for l in lines) if d), None)
        text = '\n'.join(l for l in lines if not PAGE_LABEL.match(norm(l)) and not (dl and PAGE_LEFT.search(norm(l))))
        # لا تلميح «قد يناسب شهادتك»: البطاقة تذكر مستوى الشهادة (إجازة، معهد) لا اختصاصها
        out.append({'id': uid, 'text': text, 'url': url, 'date': datetime.now(timezone.utc), 'links': [],
                    'ad': (lines[0], lines[1] if len(lines) > 1 else ''),
                    'direct': {'scope': 'hama', 'deadline': dl, 'hint': None, 'kind': kind(norm(text))}})
    return out


def collect_webpage(src, cutoff, seen=frozenset()):
    # صفحة moad.gov.sy تأتي كاملةً من الخادم، فلا حاجة إلى متصفّح.
    r = requests.get(src['url'], headers=UA, timeout=60)
    r.raise_for_status()
    return page_jobs(r.text, src, seen)


# ------------------------------------------------------------------ المصادر: سيترا (دليل مستقلّ غير رسميّ)
SYTRA_JOBS = 'https://jihat.org/api/v1/jobs'
SYTRA_LEFT = {0: 'اليوم', 1: 'غدًا', 2: 'بعد غد'}


def collect_sytra(src, cutoff, seen=frozenset()):
    """إعلانات التوظيف في سيترا (jihat.org، وكان sytra.me؛ بياناته برخصة CC BY 4.0 فيُذكر اسمه) التي تشمل المحافظة:
    بطاقة لكلّ إعلان بمناصبه وموعده وروابطه، ثمّ تذكير واحد حين يبقى على إغلاقه remind_days يومًا أو أقلّ."""
    r = requests.get(src.get('url', SYTRA_JOBS), headers=UA, timeout=40)
    r.raise_for_status()
    jobs = r.json()['data']['jobs']
    if not jobs:                    # دليلٌ لسوريا كلّها لا يخلو من إعلان
        raise ValueError('قائمة الوظائف فارغة')
    gov, remind, out = norm(src.get('governorate', 'حماة')), src.get('remind_days', 2), []
    stub = lambda i: {'id': i, 'text': '', 'url': '', 'date': None, 'links': []}  # ما زال منشورًا
    for it in jobs:
        govs = [norm(g) for g in it.get('governorates') or []]
        dl = date.fromisoformat(it['deadline']) if it.get('deadline') else None
        if gov not in govs or it.get('status') == 'closed' or (dl and dl < date.today()):
            continue
        uid, left = f"sytra:{it['slug']}", (dl - date.today()).days if dl else None
        due = remind is not None and left is not None and left <= remind
        if uid in seen and (not due or uid + ':last' in seen):
            out += [stub(uid)] + ([stub(uid + ':last')] if due else [])
            continue
        # المنصب قاموسٌ أو اسمٌ وحده (منذ 2026-12-09 كلاهما في القائمة نفسها)
        positions = [p if isinstance(p, dict) else {'title': str(p)} for p in it.get('positions') or []]
        lines = [it['title'], f"الجهة: {it.get('entity') or '؟'}"]
        if it.get('apply_url'):
            lines.append(f"📝 التقديم: {it['apply_url']}")
        if it.get('details_url') and it['details_url'] != it.get('apply_url'):
            lines.append(f"📄 التفاصيل: {it['details_url']}")
        for p in positions:
            lines.append('• ' + (p.get('title') or '؟') + (f" (العدد: {p['count']})" if p.get('count') else '')
                         + (f" — {p['qualification']}" if p.get('qualification') else ''))
        text = '\n'.join(lines)
        ns = norm(' '.join(p.get('qualification') or '' for p in positions)).replace(' ', '')
        hits = any(q in ns for q in QUAL)
        ann = it.get('announced')
        item = {'id': uid, 'text': text, 'url': it.get('page') or it.get('apply_url') or 'https://jihat.org/jobs',
                'date': datetime.fromisoformat(ann + 'T12:00:00+00:00') if ann else None, 'links': [],
                'direct': {'scope': 'all' if len(govs) >= 13 else 'hama', 'deadline': dl,
                           'hint': '🎯 قد يناسب شهادتك' if hits else None, 'kind': kind(norm(text))}}
        if uid in seen:  # أُرسلت بطاقته من قبل، وهذا تذكير الإغلاق
            out.append(stub(uid))
            item.update(id=uid + ':last', text=f"⏰ تذكير: يُغلق التقديم {SYTRA_LEFT.get(left, f'بعد {left} أيّام')}.\n{text}")
        elif due:  # إعلان جديد على وشك الإغلاق: بطاقته تكفي، فلا تذكير بعدها
            item['also'] = [uid + ':last']
        out.append(item)
    return out


# ------------------------------------------------------------------ ملفّ الشواغر (PDF)
def fetch_pdf(url):
    """(نصّ الملفّ أو None، بايتاته أو None). الملفّ الممسوح ضوئيًّا يعيد نصًّا None وبايتاته."""
    r = requests.get(url, headers=UA, timeout=60, allow_redirects=True)
    data = r.content
    if not data.startswith(b'%PDF'):
        m = re.search(r'/d/([\w-]{20,})', r.url) or re.search(r'[?&]id=([\w-]{20,})', r.url)
        if not m:
            return None, None
        data = b''
        for u, p in (('https://drive.google.com/uc', {'export': 'download', 'id': m[1]}),
                     ('https://drive.usercontent.google.com/download',
                      {'id': m[1], 'export': 'download', 'confirm': 't'})):
            data = requests.get(u, params=p, headers=UA, timeout=90).content
            if data.startswith(b'%PDF'):
                break
        if not data.startswith(b'%PDF'):
            return None, None
    try:
        from pypdf import PdfReader
    except ImportError:
        from PyPDF2 import PdfReader
    try:
        text = '\n'.join((pg.extract_text() or '') for pg in PdfReader(io.BytesIO(data)).pages)
    except Exception as e:
        log.warning('PDF text: %s', e)
        text = ''
    # الملفّ الممسوح ضوئيًّا (صور) يعطي صفحات فارغة: لا نصّ فيه، فيقرؤه الحَكَم من صوره (read_pdf)
    return (text if len(re.findall(r'[^\W\d_]', text)) >= 40 else None), data


def fetch_pdf_text(url):
    return fetch_pdf(url)[0]


def read_pdf(url):
    """ما في ملفّ الشواغر: {'text', 'count', 'match', 'cards', 'by_ai', 'low_only'}، أو None إن لم يُقرأ.
    count: الوظائف التي تشمل حماة، match: عناوين ما يناسب الشهادة، cards: فيه بطاقات «محافظة العمل».
    الملفّ النصّيّ يُحلَّل بالقواعد، والممسوح ضوئيًّا يقرؤه الحَكَم من صور صفحاته (by_ai)."""
    text, data = fetch_pdf(url)
    if text:
        count, match = analyse_pdf(text)
        return {'text': text, 'count': count, 'match': match, 'cards': 'محافظه العمل' in norm(text),
                'by_ai': False, 'low_only': None}
    v = ai.read_vacancies(data) if data else None
    if not v:
        return None
    return {'text': None, 'count': int(v.get('hama_count') or 0), 'match': [str(t) for t in v.get('matching') or []],
            'cards': bool(v.get('has_place_cards')), 'by_ai': True, 'low_only': bool(v.get('low_only'))}


def analyse_pdf(text):
    """يعيد: (عدد الوظائف التي تشمل حماة، عناوين ما يناسب الشهادة)."""
    cards, cur = [], None
    for line in text.splitlines():
        n = norm(line)
        if 'محافظه العمل' in n:
            if cur:
                cards.append(cur)
            cur = []
        elif 'المهام' in n and 'الرييسيه' in n:
            # ما قبل «المهام الرئيسية» في السطر نفسه آخرُ بيانات البطاقة (وقد يكون فيه الاختصاص)
            head = line[:line.find('المهام')] if 'المهام' in line else ''
            if cur is not None and head.strip():
                cur.append(head)
            if cur:
                cards.append(cur)
            cur = None
        elif cur is not None and line.strip():
            cur.append(line)
    if cur:
        cards.append(cur)
    if not cards:
        cards = [text.splitlines()]
    count, match = 0, []
    for c in cards:
        cn = norm(' '.join(c))
        if not (HAMA_PDF.search(cn) or ALL_GOV.search(cn)):
            continue
        count += 1
        ns = cn.replace(' ', '')
        if ('اجازه' in ns or 'جامعي' in ns) and any(q in ns for q in QUAL):
            title = TITLE_CUT.split(' ' + c[0].strip(), 1)[0].strip() or c[0].strip()
            ok = sum(1 for ch in title if '\u0600' <= ch <= '\u06ff' or ch in ' ()-/،') >= 0.85 * max(len(title), 1)
            match.append(title[:70] if ok and title else '؟')
    return count, match


# ------------------------------------------------------------------ الحكم على الإعلان
PDF_LINK = re.compile(r'bit\.ly/hiring|drive\.google\.com/file')
MAX_NAMED = 10  # أكثر عناوين الوظائف المناسبة التي تُكتب في الرسالة


# الشبكة الواسعة: ما فيه كلمة توظيف يُعرض على الحَكَم (ai.py)، وما خلا منها لا يُسأل عنه.
# تشمل كلّ ما تلتقطه القواعد (JOB وWEAK_JOB وCONTEST)، فلا يفوت الحَكَمَ ما كانت القواعد ستراه.
LOOSE = R(r'توظيف|تعيين|تعاقد|شاغر|شواغر|مسابقة|فرص عمل|فرصة عمل|فرصة وظيفية|باب التقدم|طلبات التوظيف')


def loose(t):
    return bool(LOOSE.search(t) or JOB.search(t) or WEAK_JOB.search(t) or CONTEST.search(t))


SHORT_TEXT = 200  # منشورٌ بصورة ونصٍّ أقصر من هذا قد يكون إعلانُه كلّه في الصورة، فيُعرض على الحَكَم ولو خلا من كلمات التوظيف


def image_only(it, t):
    return bool(it.get('images')) and len(t.strip()) < SHORT_TEXT


class JudgeUnavailable(Exception):
    """تعذّر الحَكَم، ولا تكفي القواعد: إعلان المنشور في صورته، أو رفضته القواعد ولم يمضِ على نشره WAIT_JUDGE
    (فقد يقبله الحَكَم): يُعاد في الفحص التالي ولا يُسجَّل."""


WAIT_JUDGE = timedelta(days=2)


def age(it):
    return datetime.now(timezone.utc) - it['date'] if it.get('date') else timedelta(0)


def evaluate(it, src, state, pending=frozenset(), judge=None):
    """يحكم على المنشور دون أن يغيّر الحالة. ما يُسجَّل بعد وصول الرسالة يعود في النتيجة
    (marks: البصمة، codes: رموز ملفّات الشواغر). pending: ما قُبل في هذا الفحص ولم يُرسل بعد.

    الحَكَم (Gemini) يجيب عن ثلاثة أسئلة: أهو إعلانٌ يُتقدَّم إليه؟ أحكوميّةٌ الجهة؟ أين العمل؟
    وتُحسب القواعد بجانبه: إن تعذّر الحَكَم حكمت القواعد (ai=None في النتيجة)، وإن رفض الحَكَم ما كانت
    القواعد سترسله عاد المنشور بعلامة quiet فيُرسل رسالةً صامتة للمراجعة بدل أن يختفي.
    judge: للتجربة (ai_replay.py)؛ الأصل ai.judge.
    صور المنشور تُرسل إلى الحَكَم مع نصّه، والمنشور بصورةٍ ونصٍّ قصير يُعرض عليه وإن خلا من كلمات التوظيف."""
    t = norm(it['text'])
    in_image = not loose(t) and image_only(it, t)
    if not loose(t) and not in_image:
        return None
    links = it.get('links', [])
    pdf = next((l for l in links if PDF_LINK.search(l)), None)
    fp = 'fp:' + (it.get('key') or fingerprint(it['text']))
    codes = set(re.findall(r'(?:hiring|applying)\d{6,}', it['text'] + ' ' + ' '.join(links)))
    hiring = {c for c in codes if c.startswith('hiring')}
    if not EXTENDED.search(t):      # تمديد الموعد خبرٌ جديد بالإعلان نفسه
        hiring |= marks_of(it)[1]
    if fp in state['seen_set'] or fp in pending or hiring & (state['codes_set'] | pending):
        return None
    trusted = bool(src.get('trusted_gov'))
    pdf_cache = {}
    by_rules = decide(it, src, t, pdf, is_job(t), trusted or is_gov(t), scope(t), None, pdf_cache)
    v = (judge or ai.judge)(it['text'], it.get('source_name') or src['name'], images=it.get('images') or (),
                            posted=it['date'].astimezone().date() if it.get('date') else None)
    if v is None and by_rules is None:
        # موعدٌ مضى صراحةً في النصّ لا يغيّره الحَكَم
        if judge is None and ai._key() and (in_image or it.get('date') and age(it) < WAIT_JUDGE and not (
                deadline(t) and expired(deadline(t), None))):
            raise JudgeUnavailable(it['id'])
        return None
    if v is None:
        res = by_rules
    else:
        place = v.get('place') if v.get('place') in ('hama', 'all', 'other', 'unknown') else 'unknown'
        res = decide(it, src, t, pdf, bool(v.get('is_call')), trusted or v.get('employer') != 'private',
                     place, v, pdf_cache)
        if res:
            res['ai_only'] = by_rules is None
        elif by_rules:
            res = dict(by_rules, quiet=True)
    if res:
        res.update(ai=v, marks={fp}, codes=hiring)
    return res


def decide(it, src, t, pdf, job, gov, sc, v, pdf_cache):
    """بقيّة الحكم بعد الأسئلة الثلاثة: المكان، وآخر موعد، وملفّ الشواغر، والفئات الدنيا.
    v: جواب الحَكَم أو None (القواعد وحدها)."""
    if not job or not gov:
        return None
    if it.get('strict_gov') and not STRONG_GOV.search(t):
        return None
    if sc == 'other' and not pdf:
        return None  # محافظة أخرى، ولا ملفّ شواغر قد تكون فيه حماة
    if sc == 'unknown' and src.get('assume_hama'):
        sc = 'hama'
    dl = deadline(t)
    if dl is None and v and v.get('deadline'):
        try:
            dl = date.fromisoformat(v['deadline'][:10])
        except ValueError:
            pass
    if expired(dl, it.get('date')):
        return None
    hint, ktext, facts = None, t, None
    if pdf:
        if pdf not in pdf_cache:
            try:
                pdf_cache[pdf] = read_pdf(pdf)
            except Exception as e:
                log.warning('PDF %s: %s', pdf, e)
                pdf_cache[pdf] = None
        facts = pdf_cache[pdf]
        if facts:
            if facts['text']:
                ktext += ' ' + norm(facts['text'])
            count, match = facts['count'], facts['match']
            # ملفّ فيه بطاقات «محافظة العمل» وليس في أيّ منها حماة: لا وظيفة لحماة، ولو قال النصّ «جميع المحافظات»
            if count == 0 and (sc in ('unknown', 'other') or (sc == 'all' and facts['cards'])):
                return None
            if sc == 'other':
                sc = 'pdf'  # النصّ يذكر محافظات أخرى، وفي ملفّ الشواغر وظائف تشمل حماة
            where = 'ملفّ الشواغر' + (' (قرأه الذكاء من صور صفحاته)' if facts['by_ai'] else '')
            if count == 0:
                hint = f'📄 لم أجد حماة صراحةً في {where}، راجعه بنفسك.'
            elif match:
                named = [m for m in dict.fromkeys(match) if m != '؟']
                shown = '، '.join(named[:MAX_NAMED]) + (
                    f'، وغيرها ({len(named) - MAX_NAMED})' if len(named) > MAX_NAMED else '')
                hint = (f'📄 عدد الوظائف التي تشمل حماة في {where}: {count}، منها {len(match)} قد تناسب شهادتك'
                        + (': ' + shown if named else ' (عناوينها غير مقروءة آليًّا، افتح الملفّ)'))
            else:
                hint = (f'📄 عدد الوظائف التي تشمل حماة في {where}: {count}، ولم أجد بينها اختصاص '
                        'اللغة العربية أو «أيّ اختصاص» صراحةً. راجعه بنفسك.')
        elif sc == 'other':
            return None  # محافظة أخرى، وملفّ الشواغر غير مقروء
        else:
            hint = '📄 تعذّرت قراءة ملفّ الشواغر آليًّا، راجعه بنفسك.'
    # وظائف الفئتين الرابعة والخامسة فقط لا تخصّ شهادته: في ملفّ الشواغر النصّيّ تحكم القاعدة، وفي الممسوح
    # ضوئيًّا ما قرأه الحَكَم من صوره، وفي نصّ المنشور الحَكَمُ (وإن تعذّر فالقاعدة).
    if facts and facts['by_ai']:
        if facts['low_only']:
            return None
    elif v and not facts:
        if v.get('low_only'):
            return None
    elif LOW.search(ktext) and not UNI.search(ktext):
        return None
    if dl is None and pdf is None and sc == 'unknown' and not src.get('trusted_gov'):
        return None
    return {'item': it, 'src': it.get('source_name') or src['name'], 'scope': sc,
            'deadline': dl, 'hint': hint, 'kind': kind(ktext)}


# ------------------------------------------------------------------ تيليغرام: الإرسال
NOISE = R(r'^(#\S+\s*)+$|^(أعجبني|تعليق|مشاركة|إرسال|عرض المزيد|See more|Like|Comment|Share)$')


def excerpt(text, n=900):
    lines = [l.strip() for l in text.splitlines()]
    lines = [l for l in lines if l and not NOISE.match(norm(l))]
    s = '\n'.join(lines)
    return s if len(s) <= n else s[:n].rsplit(' ', 1)[0] + ' …'


TG_MAX = 4000  # حدّ تيليغرام 4096 حرفًا، ويُترك هامش
TEST_TEXT = '✅ اختبار: «مراقب الوظائف» يعمل.'


def merge_ads(found):
    """وظائف البوّابة الواحدة التي ظهرت معًا لجهةٍ واحدة وبموعدٍ واحد إعلانٌ واحد: رسالةٌ واحدة فيها كلّ وظيفةٍ برابطها."""
    groups, out = {}, []
    for r in found:
        ad = r['item'].get('ad')
        key = (r['src'], ' '.join(sorted(re.split(r'\s*،\s*', norm(ad[1])))), r['deadline']) if ad and ad[1] else id(r)
        if len(groups.get(key, ())) in (0, 12):     # اثنتا عشرة وظيفة في الرسالة على الأكثر، لتتّسع لها بروابطها
            groups[key] = []
            out.append(groups[key])
        groups[key].append(r)
    for i, g in enumerate(out):
        if len(g) == 1:
            out[i] = g[0]
            continue
        text = '\n'.join([f"{len(g)} وظائف — {g[0]['item']['ad'][1]}" if len(g) > 2 else f"وظيفتان — {g[0]['item']['ad'][1]}"]
                         + [f"• {r['item']['ad'][0]}{' 🎯' if r['hint'] else ''}\n{r['item']['url']}" for r in g])
        out[i] = dict(g[0], item=dict(g[0]['item'], text=text, url=g[0].get('page') or g[0]['item']['url'], room=2800),
                      hint=next((r['hint'] for r in g if r['hint']), None),
                      kind=next((r['kind'] for r in g if r['kind'] != 'غير مذكور'), g[0]['kind']),
                      marks=set().union(*(r['marks'] for r in g)), codes=set().union(*(r['codes'] for r in g)))
    return out


def fmt(res, limit=TG_MAX):
    """نصّ الرسالة. إن طال قُصِّر المقتطف ثمّ التلميح، ويبقى الرابط في آخرها."""
    it, e = res['item'], html.escape
    head = f"🏛 <b>{e(res['src'])}</b>"
    if it.get('date'):
        head += ' — ' + it['date'].astimezone().strftime('%Y-%m-%d')
    info = [f"📍 النطاق: {SCOPE_AR[res['scope']]}", f"📑 نوع التوظيف: {res['kind']}"]
    if res['deadline']:
        info.append(f"⏳ آخر موعد: {res['deadline']:%d/%m/%Y}")
    v = res.get('ai')
    if v and v.get('image_text') and it.get('images'):
        info.insert(0, f"🖼 من الصورة: {e(v['image_text'])}")
    if v:
        info.append(f"🤖 {e(v.get('reason', ''))}"
                    + (' (قبله الحَكَم وحده، والقواعد كانت سترفضه)' if res.get('ai_only') else ''))
    elif 'ai' in res and os.environ.get('GEMINI_API_KEY'):
        info.append('⚠️ لم يفحصه الذكاء هذه المرّة، فحكمت فيه القواعد.')
    tail = []
    if it['text'].rstrip().endswith('…') and not it.get('links'):
        tail.append('✂️ النصّ مقتطع في المصدر، افتح الرابط لقراءته كاملًا.')
    tail.append(f"🔗 {e(it['url'])}")

    def build(n, hint):
        return '\n\n'.join(x for x in [head, e(excerpt(it['text'], n))] + info + ([e(hint)] if hint else []) + tail if x)

    hint = res['hint'] or ''
    for n in (it.get('room', 900), 900, 500, 200):
        msg = build(n, hint)
        if len(msg) <= limit:
            return msg
    while len(msg) > limit and len(hint) > 1:
        hint = hint[: len(hint) * 3 // 4].rstrip()
        msg = build(200, hint + ' …')
    return msg


def api(cfg, method):
    return f"https://api.telegram.org/bot{cfg['bot_token']}/{method}"


def fmt_quiet(res):
    """رسالة صامتة: منشورٌ كانت القواعد سترسله ورفضه الحَكَم، للمراجعة."""
    it, e = res['item'], html.escape
    return '\n\n'.join([
        f"🔕 <b>للمراجعة:</b> رفضه الحَكَم، وكانت القواعد سترسله.",
        f"🏛 {e(res['src'])}" + (' — ' + it['date'].astimezone().strftime('%Y-%m-%d') if it.get('date') else ''),
        e(excerpt(it['text'], 300)) or '🖼 ' + e(res['ai'].get('image_text') or ''),
        f"🤖 {e(res['ai'].get('reason', ''))}",
        f"🔗 {e(it['url'])}"])


def tg_send(cfg, text, parse_mode='HTML', silent=False):
    data = {'chat_id': cfg['chat_id'], 'text': text, 'disable_web_page_preview': 'true'}
    if silent:
        data['disable_notification'] = 'true'
    if parse_mode:
        data['parse_mode'] = parse_mode
    for _ in range(4):
        try:
            j = requests.post(api(cfg, 'sendMessage'), timeout=30, data=data).json()
        except Exception as ex:
            log.warning('send: %s', ex)
            time.sleep(5)
            continue
        if j.get('ok'):
            time.sleep(1.2)
            return True
        ra = (j.get('parameters') or {}).get('retry_after')
        if not ra:
            log.error('send failed: %s', j)
            if parse_mode and j.get('error_code') == 400:
                # رفض تيليغرام التنسيق أو الطول: تُرسل نصًّا خالصًا بدل أن تضيع
                return tg_send(cfg, html.unescape(re.sub(r'<[^>]+>', '', text))[:4096], None, silent)
            return False
        time.sleep(ra + 1)
    return False


def ensure_chat_id(cfg):
    if cfg.get('chat_id'):
        return True
    j = requests.get(api(cfg, 'getUpdates'), timeout=30).json()
    for u in reversed(j.get('result', [])):
        ch = (u.get('message') or {}).get('chat') or {}
        if ch.get('type') == 'private':
            cfg['chat_id'] = ch['id']
            save_json(CFG_PATH, cfg)
            return True
    print('لم أجد محادثة مع البوت: افتحه في تيليغرام واضغط Start ثم أعد التشغيل.')
    log.error('no chat_id yet')
    return False


# ------------------------------------------------------------------ التشغيل
def load_json(p, default):
    try:
        return json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        return default


def save_json(p, data):
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(p)


def save_state(state, touched):
    """يحفظ الحالة. ما ظهر في هذا الفحص (touched) يُنقل إلى آخر قائمة seen، فلا يُقصّ منها
    ما زال منشورًا (وظيفة طويلة الأجل في بوّابة التوظيف مثلًا) فيُرسل من جديد."""
    seen, olds = state['seen_set'], set(state['seen'])
    order = [x for x in state['seen'] if x not in touched]
    order += [x for x in touched if x in seen]
    order += [x for x in seen if x not in olds and x not in touched]
    out = {k: v for k, v in state.items() if k not in ('seen_set', 'codes_set')}
    out['seen'] = order[-8000:]
    oldc = set(state['codes'])
    out['codes'] = (state['codes'] + sorted(c for c in state['codes_set'] if c not in oldc))[-2000:]
    save_json(STATE_PATH, out)


def fail_key(src):
    """مفتاح عدّاد تعطّل المصدر في الحالة: «اسمه|رابطه أو قناته»."""
    return src['name'] + '|' + src.get('url', src.get('channel', ''))


def migrate_fail(fail, sources):
    """عدّادات التعطّل مفتاحها اسم المصدر، فإن تغيّر اسمه (صار «تيليغرام» بدل «تيلغرام» في 2026-12-10) انتقل
    عدّاده إليه، فلا يُعاد تنبيه «لم يعمل في آخر 3 محاولات» بمصدرٍ نُبّه إليه. وما لم يعد مصدرًا يُحذف عدّاده."""
    keys, out = {fail_key(s) for s in sources}, {}
    for k, n in fail.items():
        k = k.replace('تيلغرام', 'تيليغرام')
        if k in keys:
            out[k] = max(n, out.get(k, 0))
    return out


REMIND = timedelta(days=7)      # تذكيرٌ بالمصدر ما دام معطّلًا
now_iso = lambda: datetime.now(timezone.utc).isoformat(timespec='seconds')


def note_fail(cfg, state, name, err):
    """يعدّ إخفاق المصدر. وينبّه بعد ثلاثةٍ متتالية، ثمّ كلّ أسبوع. (told: وقت آخر تنبيهٍ وصل.)"""
    n = state['fail'].get(name, 0) + 1
    state['fail'][name] = n
    log.warning('source %s failed (%d): %s', name, n, err)
    if n < 3:
        return
    told, who = state.setdefault('told', {}), html.escape(name.split('|')[0])
    if not told.get(name):
        if tg_send(cfg, f'⚠️ المصدر «{who}» لم يعمل في آخر 3 محاولات. سأستمرّ في المحاولة.'):
            told[name] = now_iso()
    elif datetime.now(timezone.utc) - datetime.fromisoformat(told[name]) >= REMIND:
        if tg_send(cfg, f'⚠️ المصدر «{who}» ما زال معطّلًا (منذ {n} محاولة)، فإعلاناته لا تصلك منه.'):
            told[name] = now_iso()


def note_ok(cfg, state, name):
    state['fail'][name] = 0
    if name in state.get('told', {}) and tg_send(cfg, f'✅ عاد المصدر «{html.escape(name.split("|")[0])}» يعمل.'):
        state['told'].pop(name)


SILENT_DAYS = 40


def note_silent(cfg, state, src):
    """قناةٌ مفتوحة لم تنشر منذ SILENT_DAYS يومًا لعلّها تُركت إلى غيرها (قناة وزارة التربية القديمة، 2026-08): يُنبَّه
    إليها مرّةً واحدة، ثمّ حين تعود وتسكت من جديد."""
    name, newest, silent = fail_key(src), src.get('newest'), state.setdefault('silent', {})
    if not newest:
        return
    if datetime.now(timezone.utc) - newest < timedelta(days=SILENT_DAYS):
        silent.pop(name, None)
    elif name not in silent and tg_send(cfg, f"🔇 «{html.escape(src['name'])}» لم تنشر شيئًا منذ {newest:%d/%m/%Y}. "
                                             'لعلّ الجهة انتقلت إلى قناةٍ أخرى: https://t.me/' + src['channel']):
        silent[name] = now_iso()


def tell_unread(cfg, items):
    """منشوراتٌ لم يستطع البوت قراءتها حتّى آخر مدّتها (تعذّر الحَكَم أيّامًا، أو خطأ): رسالةٌ صامتة واحدة بروابطها،
    فلا تسقط بلا خبر. ويعيد معرّفات ما وصل خبره."""
    done = set()
    for i in range(0, len(items), 25):
        part = items[i:i + 25]
        lines = [f"• {html.escape(name)}: {html.escape(it['url'])}" for it, name in part]
        if tg_send(cfg, f'🔕 <b>لم أستطع قراءة {len(part)} من المنشورات</b> (لم يُجب الحَكَم أيّامًا)، فقد يكون فيها إعلان:\n\n'
                   + '\n'.join(lines), silent=True):
            done |= {it['id'] for it, _ in part}
    return done


def run():
    cfg = load_json(CFG_PATH, None)
    if not cfg or not ensure_chat_id(cfg):
        return
    state = load_json(STATE_PATH, {})
    state.setdefault('seen', []); state.setdefault('codes', [])
    state['fail'] = migrate_fail(state.get('fail') or {}, cfg.get('sources', []))
    if 'told' not in state:         # قبل 2026-12-22 كان التنبيه عند 3 ولا يُكتب وقته
        state['told'] = {k: now_iso() for k, n in state['fail'].items() if n >= 3}
    state['told'] = {k: v for k, v in state['told'].items() if k in state['fail']}
    state.setdefault('tries', {})   # وظيفةٌ تعذّرت تفاصيلها: عدد محاولاتها
    first = not state.get('first_done')
    state['seen_set'], state['codes_set'] = set(state['seen']), set(state['codes'])
    days = cfg.get('first_run_lookback_days', 30) if first else cfg.get('lookback_days', 5)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    # found: ما سيُرسل. pending: معرّفاته وبصماته، حتّى لا يُقبل مرّتين في هذا الفحص.
    # touched: كلّ ما ظهر في هذا الفحص (انظر save_state).
    # المرفوض يُسجَّل في seen فورًا، أمّا المقبول فلا يُسجَّل إلّا بعد وصول رسالته، فما لم يصل يُعاد في الفحص التالي.
    found, pending, touched, unread = [], set(), {}, []
    last_day = timedelta(days=days - 1)     # بعده يخرج المنشور من مدّة النظر

    def consider(items, src):
        for it in items:
            touched[it['id']] = None
            if it['id'] in state['seen_set'] or it['id'] in pending:
                continue
            if it.get('seed'):  # يُسجَّل بلا رسالة: علامة مصدر، أو ما نُبّه إليه قبل تغيير معرّفاته (page_jobs)
                state['seen_set'].add(it['id'])
                continue
            s = dict(src, assume_hama=it.get('assume_hama', src.get('assume_hama')))
            if it.get('direct'):
                # قوائم الوظائف لا تعرض إلّا المفتوح: فما لا موعد له لا يُترك لقِدم تاريخه
                if expired(it['direct'].get('deadline'), None):
                    state['seen_set'].add(it['id'])
                    continue
                t, (vac, grp) = norm(it['text']), marks_of(it)
                told = state['codes_set'] | pending
                # أُرسلت من مصدرٍ آخر: الوظيفة برمزها، أو الإعلان كلّه برقم مجموعته (والتذكير بالإغلاق يبقى)
                again = not it['id'].endswith(':last') and (vac and vac <= told or grp and grp <= told)
                if again or (LOW.search(t) or BASIC.search(t)) and not UNI.search(t):
                    log.info('%s: %s', 'already sent' if again else 'low category', it['url'])
                    state['seen_set'].update({it['id'], *([] if again else it.get('also', ()))})
                    continue
                if it.get('partial') and state['tries'].get(it['id'], 0) < 3:
                    state['tries'][it['id']] = state['tries'].get(it['id'], 0) + 1
                    continue
                state['tries'].pop(it['id'], None)
                if it.get('partial'):
                    it['direct']['hint'] = 'ℹ️ تعذّرت قراءة تفاصيلها وشروطها، افتح الرابط.'
                pending.update({it['id']}, vac, grp)
                found.append(dict(it['direct'], item=it, src=src['name'], marks={it['id'], *it.get('also', ())},
                                  codes=vac | grp, page=src.get('url')))
                continue
            try:
                res = evaluate(it, s, state, pending)
            except JudgeUnavailable:
                log.info('judge unavailable, retry next scan: %s', it['id'])
                if age(it) > last_day:
                    unread.append((it, src['name']))
                continue
            except Exception as e:
                log.exception('evaluate %s: %s', it['id'], e)
                if age(it) > last_day:
                    unread.append((it, src['name']))
                continue  # يُعاد الحكم عليه في الفحص التالي
            if res:
                res['marks'].add(it['id'])
                pending.update(res['marks'], res['codes'])
                found.append(res)
            else:
                state['seen_set'].add(it['id'])

    for src in cfg.get('sources', []):
        if not src.get('enabled', True):
            continue
        try:
            items = {'telegram': collect_tg, 'rss': collect_rss, 'tawzeef': collect_tawzeef,
                     'webpage': collect_webpage, 'sytra': collect_sytra}[src['type']](src, cutoff, state['seen_set'])
        except Exception as e:
            note_fail(cfg, state, fail_key(src), e)
            continue
        note_ok(cfg, state, fail_key(src))
        note_silent(cfg, state, src)
        consider(items, src)
        save_state(state, touched)      # فإن قُطع الفحص لم يُسأل الحَكَم ثانيةً عمّا حكم فيه

    far = datetime(1970, 1, 1, tzinfo=timezone.utc)
    found.sort(key=lambda r: r['item'].get('date') or far)
    found = merge_ads(found)
    sent = failed = 0
    for r in found:
        if tg_send(cfg, fmt_quiet(r), silent=True) if r.get('quiet') else tg_send(cfg, fmt(r)):
            sent += 1
            state['seen_set'].update(r['marks'])
            state['codes_set'].update(r['codes'])
            save_state(state, touched)  # بعد كلّ رسالة: إن توقّف التشغيل في منتصفه لم يتكرّر ما وصل
            log.info('%s: %s | %s', 'quiet' if r.get('quiet') else 'sent', r['src'], r['item']['url'])
        else:
            failed += 1
            log.error('not sent, will retry next scan: %s | %s', r['src'], r['item']['url'])
    if unread:
        state['seen_set'] |= tell_unread(cfg, unread)
    if first:
        tg_send(cfg, f'✅ بدأ «مراقب الوظائف» يتابع إعلانات التوظيف الحكوميّ في حماة. أرسلت {sent} إعلانًا ما زال '
                     f'باب التقديم فيه مفتوحًا من آخر {days} يومًا. من الآن سأرسل الجديد فقط.')
    # scan_failing يكتبه ملفّ التشغيل حين يفشل فحص وينبّه، فأوّل فحص ناجح بعده يخبر بعودته.
    if state.get('scan_failing') and tg_send(cfg, '✅ عاد فحص الوظائف يعمل.'):
        state.pop('scan_failing')
    # DUE_ERROR: لم يفهم due.py سطر المواعيد، فصارت كلّ نبضة تفحص احتياطًا. يُنبَّه مرّةً واحدة.
    if os.environ.get('DUE_ERROR'):
        if not state.get('due_error') and tg_send(
                cfg, '⚠️ سطر المواعيد SLOTS في ملفّ التشغيل لا يُفهم، فصار البوت يفحص كلّ ساعة احتياطًا. '
                     'صحّحه بصيغة مثل: 09:07 12:07 15:07 18:07'):
            state['due_error'] = True
    else:
        state.pop('due_error', None)
    state['tries'] = {k: n for k, n in state['tries'].items() if k in touched}
    state['first_done'] = True
    state['last_run'] = datetime.now().isoformat(timespec='seconds')
    save_state(state, touched)
    log.info('run done: %d candidates, %d sent, %d failed', len(found), sent, failed)
    print(f'تمّ: {sent} رسالة' + (f'، وتعذّر إرسال {failed} (يُعاد في الفحص التالي).' if failed else '.'))


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['--test']:
        c = load_json(CFG_PATH, None)
        if c and ensure_chat_id(c):
            ok = tg_send(c, TEST_TEXT)
            print('ok' if ok else 'failed')
            sys.exit(0 if ok else 1)
        sys.exit(1)
    else:
        run()
