# -*- coding: utf-8 -*-
"""اختبارات «مراقب الوظائف» بلا شبكة ولا إرسال:   py -3 tests\\test_jobwatch.py

تغطّي ما أُصلح في 2026-12-10: صفحة الوظائف بطاقةً بطاقة (فلا يتكرّر تنبيهها)، وترحيل الحالة بلا رسائل،
وعدّادات تعطّل المصادر بعد تصحيح أسمائها، والتسمية الواحدة، ونبضة الصحّة في كلّ نبضة سليمة."""
import json, logging, re, sys, tempfile, unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent     # مجلّد البوت: فيه البرنامج وملفّاته
sys.path.insert(0, str(ROOT))

import jobwatch as jw      # noqa: E402
import ai, due, probe      # noqa: E402

# الاختبارات لا تكتب jobwatch.log
for _h in [h for h in logging.getLogger().handlers if isinstance(h, logging.FileHandler)]:
    logging.getLogger().removeHandler(_h)
logging.disable(logging.CRITICAL)

CFG = json.loads((ROOT / 'config.public.json').read_text(encoding='utf-8'))
PAGE = next(s for s in CFG['sources'] if s['type'] == 'webpage')
SITE = 'https://moad.gov.sy'
TODAY = date(2026, 12, 9)


def card(code, title, employers, cat, vac, edu, left):
    return (f'<div class="card"><a href="/recruitment/jobs/{code}"><h6>{title}</h6><p>{employers}</p>'
            f'<div><p>{cat}</p></div><div><p>{vac}</p></div><div><p>حماة</p></div><div><p>{edu}</p></div>'
            f'<p>{left}</p><span>عرض التفاصيل</span></a></div>')


def page(*cards, empty=False):
    body = '<p>لا توجد وظائف متاحة حالياً</p>' if empty else ''.join(cards)
    return ('<html><head><script>var t = "لا توجد وظائف متاحة حالياً";</script></head><body><nav><a href="/">x</a></nav>'
            '<main><a href="/">الرئيسية</a><a href="/recruitment/main">بوابة الوظائف</a>'
            f'<h3>جميع الوظائف في محافظة حماة</h3><span>تتوفّر {len(cards)} وظيفة حالياً</span>{body}'
            '<p>شارك الوظائف في محافظة حماة</p></main></body></html>')


A = card('MD26001340', 'أخصائي دعم مهني', 'وزارة الشؤون الاجتماعية والعمل، المؤسسة العامة للتأمينات الاجتماعية فرع حماة',
         'الفئة الأولى', 'شاغر واحد متاح', 'إجازة جامعية، ماجستير، دكتوراه', 'ينتهي التقديم اليوم')
# البطاقة نفسها كما تعيدها الصفحة في طلبٍ آخر: ترتيب الجهات والمؤهّلات مقلوب، وعدد الشواغر تغيّر
A2 = card('MD26001340', 'أخصائي دعم مهني', 'المؤسسة العامة للتأمينات الاجتماعية فرع حماة، وزارة الشؤون الاجتماعية والعمل',
          'الفئة الأولى', '3 شواغر متاحة', 'دكتوراه، ماجستير، إجازة جامعية', 'ينتهي التقديم غداً')
B = card('MD26001200', 'مراقب دخل', 'الهيئة العامة للضرائب والرسوم', 'الفئة الأولى', 'شواغر متعددة',
         'إجازة جامعية، ماجستير', 'ينتهي التقديم خلال 11 يوماً')
C = card('MD26001999', 'محاسب إدارة', 'وزارة المالية', 'الفئة الأولى', 'شواغر متعددة', 'إجازة جامعية',
         'ينتهي التقديم خلال يومين')
MARK = 'pagejobs:' + PAGE['url']
ID = lambda code: f'pagejob:{SITE}/recruitment/jobs/{code}'


def to_send(items):
    return [i for i in items if i.get('direct')]


class PageJobs(unittest.TestCase):
    def test_one_card_per_job(self):
        items = jw.page_jobs(page(A, B), PAGE, frozenset(), TODAY)
        self.assertEqual([i['id'] for i in items], [MARK, ID('MD26001340'), ID('MD26001200')])
        self.assertTrue(items[0].get('seed') and not items[0].get('direct'))
        a, b = to_send(items)
        self.assertEqual(a['url'], SITE + '/recruitment/jobs/MD26001340')
        self.assertEqual(a['direct']['deadline'], TODAY)
        self.assertEqual(b['direct']['deadline'], TODAY + timedelta(days=11))
        self.assertEqual(a['direct']['scope'], 'hama')
        self.assertIn('أخصائي دعم مهني', a['text'])
        self.assertIn('إجازة جامعية، ماجستير، دكتوراه', a['text'])
        self.assertNotIn('عرض التفاصيل', a['text'])
        self.assertNotIn('ينتهي التقديم', a['text'])  # صار «⏳ آخر موعد» في الرسالة

    def test_message_text(self):
        it = to_send(jw.page_jobs(page(B), PAGE, frozenset(), TODAY))[0]
        msg = jw.fmt(dict(it['direct'], item=it, src=PAGE['name']))
        self.assertIn('مراقب دخل', msg)
        self.assertIn('⏳ آخر موعد: 20/12/2026', msg)
        self.assertIn('🔗 ' + SITE + '/recruitment/jobs/MD26001200', msg)

    def test_reordered_card_is_the_same_job(self):
        """سبب التكرار: الصفحة تبدّل ترتيب المؤهّلات والجهات. المعرّف رابط الوظيفة، فلا يتغيّر."""
        first = jw.page_jobs(page(A, B), PAGE, frozenset(), TODAY)
        seen = frozenset(i['id'] for i in first)
        again = jw.page_jobs(page(B, A2), PAGE, seen, TODAY)
        self.assertEqual(to_send(again), [])
        self.assertEqual({i['id'] for i in again}, set(seen))  # ما زالت منشورة: تبقى في آخر seen

    def test_only_the_new_job_is_sent(self):
        seen = frozenset([MARK, ID('MD26001340'), ID('MD26001200')])
        new = to_send(jw.page_jobs(page(C, A2, B), PAGE, seen, TODAY))
        self.assertEqual([i['id'] for i in new], [ID('MD26001999')])
        self.assertEqual(new[0]['direct']['deadline'], TODAY + timedelta(days=2))

    def test_migration_from_page_fingerprint_is_silent(self):
        """الحالة فيها بصمات الصفحة القديمة (page:<12 خانة>): ما في الصفحة يُسجَّل بلا رسائل."""
        seen = frozenset(['page:bd32858b8757', 'page:93dc5c531d50', 'tg:SyMOAD/1'])
        items = jw.page_jobs(page(A, B), PAGE, seen, TODAY)
        self.assertEqual(to_send(items), [])
        self.assertTrue(all(i.get('seed') for i in items))
        self.assertEqual([i['id'] for i in items], [MARK, ID('MD26001340'), ID('MD26001200')])
        # بعد الترحيل: الجديد يُرسل، ولو بقيت البصمات القديمة في الحالة
        after = seen | {i['id'] for i in items}
        self.assertEqual([i['id'] for i in to_send(jw.page_jobs(page(A, B, C), PAGE, after, TODAY))], [ID('MD26001999')])

    def test_migration_on_an_empty_page_still_sends_later_jobs(self):
        seen = frozenset(['page:bd32858b8757'])
        items = jw.page_jobs(page(empty=True), PAGE, seen, TODAY)
        self.assertEqual([i['id'] for i in items], [MARK])
        after = seen | {MARK}
        self.assertEqual(len(to_send(jw.page_jobs(page(A), PAGE, after, TODAY))), 1)

    def test_empty_page_and_changed_layout(self):
        self.assertEqual(to_send(jw.page_jobs(page(empty=True), PAGE, frozenset(), TODAY)), [])
        with self.assertRaises(ValueError):  # لا وظائف ولا عبارة «لا توجد وظائف»: مصدرٌ متعطّل لا صفحة فارغة
            jw.page_jobs(page(), PAGE, frozenset(), TODAY)

    def test_countdown(self):
        for line, days in (('ينتهي التقديم اليوم', 0), ('ينتهي التقديم غداً', 1), ('ينتهي التقديم خلال يومين', 2),
                           ('ينتهي التقديم خلال 3 أيام', 3), ('ينتهي التقديم خلال ١١ يوماً', 11)):
            self.assertEqual(jw.page_deadline(line, TODAY), TODAY + timedelta(days=days), line)
        self.assertIsNone(jw.page_deadline('حماة', TODAY))
        # عدّاد لا يُفهم يبقى في نصّ البطاقة
        it = to_send(jw.page_jobs(page(card('X1', 'وظيفة', 'جهة', 'ف', 'ش', 'م', 'ينتهي التقديم قريباً')), PAGE, frozenset(), TODAY))[0]
        self.assertIsNone(it['direct']['deadline'])
        self.assertIn('ينتهي التقديم قريباً', it['text'])


class Scan(unittest.TestCase):
    """run() كاملًا على حالةٍ في مجلّد مؤقّت، والإرسال مسجَّل لا مُرسَل."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        self.cfg, self.state = d / 'config.json', d / 'state.json'
        self.cfg.write_text(json.dumps({'bot_token': 'x', 'chat_id': 1, 'sources': [PAGE]}, ensure_ascii=False), encoding='utf-8')
        self.sent, self.html = [], page(A, B)
        ps = [mock.patch.object(jw, 'CFG_PATH', self.cfg), mock.patch.object(jw, 'STATE_PATH', self.state),
              mock.patch.object(jw, 'tg_send', lambda cfg, text, *a, **k: self.sent.append(text) or True),
              mock.patch.object(jw, 'collect_webpage', lambda src, cutoff, seen=frozenset(): jw.page_jobs(self.html, src, seen)),
              mock.patch('builtins.print')]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.dir.cleanup)

    def write(self, **state):
        self.state.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')

    def read(self):
        return json.loads(self.state.read_text(encoding='utf-8'))


class Run(Scan):
    def test_old_state_gets_no_message_then_one_per_new_job(self):
        old = ['tg:SyMOAD/1', 'page:bd32858b8757', 'page:93dc5c531d50']
        self.write(first_done=True, seen=old, codes=[], fail={})
        jw.run()
        self.assertEqual(self.sent, [])  # الترحيل صامت
        seen = self.read()['seen']
        self.assertTrue({MARK, ID('MD26001340'), ID('MD26001200')} <= set(seen))
        self.assertTrue(set(old) <= set(seen))
        self.html = page(B, A2)          # الصفحة نفسها بترتيبٍ آخر
        jw.run()
        self.assertEqual(self.sent, [])
        self.html = page(C, A2, B)       # وظيفة جديدة
        jw.run()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('محاسب إدارة', self.sent[0])
        jw.run()
        self.assertEqual(len(self.sent), 1)  # مرّةً واحدة

    def test_unsent_job_is_retried(self):
        self.html = page(B, C)
        self.write(first_done=True, seen=[MARK], codes=[], fail={})
        with mock.patch.object(jw, 'tg_send', lambda *a, **k: False):
            jw.run()
        self.assertEqual(self.read()['seen'], [MARK])
        jw.run()
        self.assertEqual(len(self.sent), 2)

    def test_jobs_of_one_ad_come_in_one_message(self):
        who = 'وزارة الأشغال العامة والإسكان، مركز التدريب المهني في حماة'
        jobs = [card(f'MD260016{n}', f'مدرّب مهني {n}', who, 'الفئة الثانية', 'شاغر واحد متاح', 'معهد متوسط', 'ينتهي التقديم خلال 5 أيام')
                for n in range(47, 60)]
        low = card('MD26001700', 'حرس منشآت', who, 'الفئة الخامسة', 'شاغر', 'شهادة التعليم الأساسي (تاسع)', 'ينتهي التقديم خلال 5 أيام')
        self.write(first_done=True, seen=[MARK], codes=[], fail={})
        self.html = page(*jobs, low, C)
        jw.run()
        self.assertEqual(len(self.sent), 3)                 # 12 ثمّ واحدة، والمحاسب لجهةٍ أخرى
        self.assertIn('12 وظائف — ' + who, self.sent[0])
        self.assertTrue(all(f'MD260016{n}' in self.sent[0] for n in range(47, 59)))
        self.assertFalse(any('حرس' in m for m in self.sent))  # دون الثانويّة لا يُرسل
        self.assertIn(ID('MD26001700'), self.read()['seen'])
        self.assertIn('MD26001650', self.read()['codes'])

    def test_what_was_sent_from_the_ministry_is_not_sent_again(self):
        item = lambda i, text, url='https://x/' + 'a', **k: dict({'id': i, 'text': text, 'url': url, 'date': None, 'links': [],
                'direct': {'scope': 'hama', 'deadline': None, 'hint': None, 'kind': 'تعاقد'}}, **k)
        got = [item('tz:1', 'مدرّب، رمز الشاغر: MD26001650.'), item('tz:2', 'محاسب، رمز الشاغر: MD26001777.'),
               item('sytra:a', 'مراكز التدريب\n📝 التقديم: https://moad.gov.sy/recruitment/jobs?group=26121701'),
               item('sytra:a:last', '⏰ تذكير: https://moad.gov.sy/recruitment/jobs?group=26121701')]
        self.write(first_done=True, seen=[MARK], codes=['MD26001650', 'group26121701'], fail={})
        with mock.patch.object(jw, 'collect_webpage', lambda *a: got):
            jw.run()
        self.assertEqual(len(self.sent), 2)
        self.assertTrue('محاسب' in self.sent[0] and 'تذكير' in self.sent[1])
        self.assertEqual(jw.marks_of({'text': 'MD26001650', 'links': ['https://moad.gov.sy/recruitment/jobs?group=26121701']}),
                         ({'MD26001650'}, {'group26121701'}))
        self.assertTrue(jw.EXTENDED.search(jw.norm('تمديد مهلة التقديم')) and not jw.EXTENDED.search(jw.norm('تمديدات صحية')))

    def test_a_channel_left_behind_is_told_once(self):
        src, state = {'name': 'وزارة', 'type': 'telegram', 'channel': 'old'}, {}
        old, new = datetime.now(timezone.utc) - timedelta(days=90), datetime.now(timezone.utc)
        for d in (old, old, new, old):
            jw.note_silent({}, state, dict(src, newest=d))
        self.assertEqual(len(self.sent), 2)
        self.assertIn('t.me/old', self.sent[0])

    def test_fail_counters_follow_the_renamed_sources(self):
        src = {'name': 'محافظة حماة (تيليغرام)', 'type': 'telegram', 'channel': 'HamaGov1'}
        self.cfg.write_text(json.dumps({'bot_token': 'x', 'chat_id': 1, 'sources': [src]}, ensure_ascii=False), encoding='utf-8')
        self.write(first_done=True, seen=[], codes=[],
                   fail={'محافظة حماة (تيلغرام)|HamaGov1': 5, 'سانا|https://sana.sy/?s=x&feed=rss2': 2})

        def boom(*a, **k):
            raise OSError('down')
        with mock.patch.object(jw, 'collect_tg', boom):
            jw.run()
        self.assertEqual(self.read()['fail'], {'محافظة حماة (تيليغرام)|HamaGov1': 6})
        self.assertEqual(self.sent, [])  # نُبّه إليه عند 3، فلا يُعاد التنبيه


class Reply:
    def __init__(self, text='', url='https://t.me/s/x', status=200, js=None):
        self.text, self.content, self.url, self.status_code, self.js = text, text.encode('utf-8'), url, status, js

    def json(self):
        return self.js

    def raise_for_status(self):
        if self.status_code >= 400:
            raise jw.requests.HTTPError(str(self.status_code))


def ago(**k):
    return datetime.now(timezone.utc) - timedelta(**k)


class Sources(Scan):
    """مصادر تعطّلت أو نقص جوابها، وحَكَمٌ لا يجيب."""
    TG = {'name': 'وزارة التربية (تيليغرام)', 'type': 'telegram', 'channel': 'x', 'trusted_gov': True}

    def setUp(self):
        super().setUp()
        self.items = []
        self.use(self.TG)
        self.key = jw.fail_key(self.TG)
        for p in (mock.patch.object(jw, 'collect_tg', lambda src, cutoff, seen=frozenset(): self.collect()),
                  mock.patch.object(jw.time, 'sleep', lambda s: None), mock.patch.object(ai, '_key', lambda: 'k'),
                  mock.patch.object(ai, 'judge', lambda *a, **k: self.answer)):
            p.start()
            self.addCleanup(p.stop)
        self.answer = None
        self.write(first_done=True, seen=[], codes=[], fail={})

    def use(self, src):
        self.cfg.write_text(json.dumps({'bot_token': 'x', 'chat_id': 1, 'sources': [src]}, ensure_ascii=False), encoding='utf-8')

    def collect(self):
        if isinstance(self.items, Exception):
            raise self.items
        return [dict(i) for i in self.items]

    def test_a_closed_channel_is_a_failed_source(self):
        with mock.patch.object(jw.requests, 'get', lambda *a, **k: Reply('<html></html>', url='https://t.me/x')):
            self.assertRaises(ValueError, jw.tg_page, 'x')
        with mock.patch.object(jw.requests, 'get', lambda *a, **k: Reply('<html></html>')):
            self.assertRaises(ValueError, jw.tg_page, 'x')
            self.assertEqual(jw.tg_page('x', q='#حماة'), [])         # بحثٌ بلا نتائج
            self.assertEqual(jw.tg_page('x', before=20), [])         # آخر القناة

    def test_other_empty_or_refused_answers(self):
        src = {'url': 'https://a/', 'name': 'a'}
        for f, bad in ((jw.collect_rss, Reply('<html>x</html>')), (jw.collect_tawzeef, Reply(js={'result': None})),
                       (jw.collect_tawzeef, Reply(status=500, js={})), (jw.collect_sytra, Reply(js={'data': {'jobs': []}}))):
            with mock.patch.object(jw.requests, 'get', lambda *a, **k: bad):
                with self.assertRaises(Exception):
                    f(src, None)
        with mock.patch.object(jw.requests, 'get', lambda *a, **k: Reply('<rss><channel></channel></rss>')):
            self.assertEqual(jw.collect_rss(src, None), [])

    def test_sytra_positions_are_names_or_records(self):
        job = {'slug': 's', 'title': 'مسابقة', 'governorates': ['حماة'], 'status': 'open', 'announced': '2026-12-09',
               'positions': ['هيئة تدريسية', {'title': 'مدرّس', 'count': 2, 'qualification': 'لغة عربية'}]}
        with mock.patch.object(jw.requests, 'get', lambda *a, **k: Reply(js={'data': {'jobs': [job]}})):
            text = jw.collect_sytra({}, None)[0]['text']
        self.assertIn('• هيئة تدريسية\n• مدرّس (العدد: 2) — لغة عربية', text)

    def test_broken_source_is_said_then_each_week_then_its_return(self):
        self.items = OSError('down')
        for _ in range(5):
            jw.run()
        self.assertEqual(len(self.sent), 1)
        st = self.read()
        st['told'][self.key] = ago(days=8).isoformat()
        self.write(**st)
        jw.run()
        jw.run()
        self.assertEqual(len(self.sent), 2)
        self.assertIn('ما زال معطّلًا', self.sent[1])
        self.items = []
        jw.run()
        jw.run()
        self.assertEqual(self.sent[2:], ['✅ عاد المصدر «وزارة التربية (تيليغرام)» يعمل.'])
        self.assertEqual(self.read()['told'], {})

    AD = 'تعلن وزارة التربية عن مسابقة لانتقاء مدرسين في حماة، يبدأ التقدّم'

    def post(self, text=AD, **k):
        return dict({'id': 'tg:x/1', 'text': text, 'url': 'https://t.me/x/1', 'date': ago(hours=3), 'links': [], 'images': []}, **k)

    def test_a_rejected_ad_waits_for_the_judge(self):
        self.items = [self.post()]
        self.assertFalse(jw.is_job(jw.norm(self.AD)))
        jw.run()
        self.assertEqual((self.sent, self.read()['seen']), ([], []))
        self.answer = {'is_call': True, 'employer': 'gov', 'place': 'hama', 'low_only': False, 'deadline': None, 'reason': 'إعلان'}
        jw.run()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('tg:x/1', self.read()['seen'])

    def test_after_two_days_the_rules_decide(self):
        self.items = [self.post(date=ago(days=3))]
        jw.run()
        self.assertEqual((self.sent, self.read()['seen']), ([], ['tg:x/1']))

    def test_a_picture_never_read_is_told_on_its_last_day(self):
        pic = self.post('صورة', images=['https://a/1.jpg'], date=ago(days=2))
        self.items = [pic]
        jw.run()
        self.assertEqual((self.sent, self.read()['seen']), ([], []))
        pic['date'] = ago(days=4, hours=6)
        jw.run()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('https://t.me/x/1', self.sent[0])
        jw.run()
        self.assertEqual(len(self.sent), 1)

    def test_a_job_without_its_details_is_tried_again_three_times(self):
        src = {'name': 'بوابة', 'type': 'tawzeef'}
        self.use(src)
        job = {'id': 7, 'title': 'مدقّق لغوي', 'slug': 's7', 'company': {'companyName': 'وزارة الإعلام'}, 'publishedAt': '2026-01-01T00:00:00Z'}
        full = [False]

        def get(url, **k):
            if url.endswith('List'):
                return Reply(js={'result': {'items': [dict(job)]}})
            return Reply(js={'result': dict(job, requirements='إجازة جامعية في اللغة العربية')}) if full[0] else Reply(status=502)
        with mock.patch.object(jw.requests, 'get', get):
            jw.run()
            self.assertEqual((self.sent, self.read()['tries']), ([], {'tz:7': 1}))
            full[0] = True
            jw.run()
            self.assertIn('قد يناسب شهادتك', self.sent[0])            # وتاريخ نشرها القديم لا يُسقطها: القائمة للمفتوح
            self.assertEqual(self.read()['tries'], {})
            self.write(first_done=True, seen=[], codes=[], fail={})
            full[0] = False
            for _ in range(4):
                jw.run()
            self.assertEqual(len(self.sent), 2)
            self.assertIn('تعذّرت قراءة تفاصيلها', self.sent[1])


class Judge(unittest.TestCase):
    def setUp(self):
        for k, v in (('_down_until', 0.0), ('_spent', 0.0), ('_model', 'fast'), ('_rested', set()), ('_names', set())):
            p = mock.patch.object(ai, k, v)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(ai, '_key', lambda: 'k')
        p.start()
        self.addCleanup(p.stop)

    def test_the_judge_knows_when_the_post_was_published(self):
        asked = []
        with mock.patch.object(ai, '_ask', lambda parts, *a: asked.append(parts[0]['text'])):
            ai.judge('غدًا آخر يوم', posted=date(2026, 12, 20))
        self.assertIn('نُشر المنشور في 2026-12-20، واليوم ' + date.today().isoformat(), asked[0])

    def test_a_judge_that_does_not_answer_does_not_hold_the_scan(self):
        clock, asked = [1000.0], []

        def post(*a, timeout=0, **k):
            asked.append(1)
            clock[0] += timeout
            raise ai.requests.ReadTimeout('slow')
        with mock.patch.object(ai.requests, 'post', post), mock.patch.object(ai.time, 'time', lambda: clock[0]), \
                mock.patch.object(ai.time, 'sleep', lambda s: clock.__setitem__(0, clock[0] + s)):
            for _ in range(20):
                self.assertIsNone(ai._ask([], {}, 'x'))
        self.assertLess(clock[0] - 1000, 13 * 60)
        self.assertLessEqual(len(asked), 6)


class Place(unittest.TestCase):
    def test_words_that_only_look_like_hama(self):
        for t in ('مديرية التربية في حلب تعلن عن شواغر حماه الله', 'حماها الله من كلّ سوء، حلب', 'المظاهرات السلمية في حلب', 'تصوران في حلب'):
            self.assertEqual(jw.scope(jw.norm(t)), 'other', t)
        for t in ('شواغر بحماة', 'في محافظة حماة، وحلب', '#محافظة_حماة', 'وبحماة وحلب', 'مدينة السلمية', 'في سلمية', 'محردة'):
            self.assertEqual(jw.scope(jw.norm(t)), 'hama', t)


class State(unittest.TestCase):
    def test_migrate_fail(self):
        srcs = [{'name': 'أ (تيليغرام)', 'channel': 'a'}, {'name': 'ب', 'url': 'http://b'}]
        got = jw.migrate_fail({'أ (تيلغرام)|a': 2, 'ب|http://b': 0, 'قديم|x': 7}, srcs)
        self.assertEqual(got, {'أ (تيليغرام)|a': 2, 'ب|http://b': 0})
        self.assertEqual(jw.migrate_fail({'أ (تيلغرام)|a': 1, 'أ (تيليغرام)|a': 4}, srcs), {'أ (تيليغرام)|a': 4})

    def test_no_dedupe_key_uses_a_source_name(self):
        """معرّفات ما أُرسل لا تحمل اسم المصدر، فتصحيح الأسماء لا يعيد إرسال شيء."""
        real = json.loads((ROOT /'state.json').read_text(encoding='utf-8'))
        names = {s['name'] for s in CFG['sources']} | {s['name'].replace('تيليغرام', 'تيلغرام') for s in CFG['sources']}
        self.assertFalse([x for x in real['seen'] if any(n in x for n in names)])
        self.assertTrue(all(re.match(r'(tg|rss|tz|page|pagejob|pagejobs|sytra|fp):', x) for x in real['seen']))


class Config(unittest.TestCase):
    def test_sources(self):
        kinds = {'telegram', 'rss', 'tawzeef', 'webpage', 'sytra'}
        keys = [jw.fail_key(s) for s in CFG['sources']]
        self.assertEqual(len(keys), len(set(keys)))
        for s in CFG['sources']:
            self.assertIn(s['type'], kinds)
            if s['type'] == 'webpage':
                re.compile(s['job_link'])
                self.assertTrue(s['empty_marker'] and s['url'].startswith('https://'))

    def test_probe_knows_every_type(self):
        class Resp:
            status_code, text, content = 200, '<item >', b'x'

            def json(self):
                return {'data': {'jobs': [1, 2, 3]}, 'result': {'items': []}}
        with mock.patch.object(probe.requests, 'get', lambda *a, **k: Resp()):
            for s in CFG['sources']:
                url, code, info = probe.probe(s)
                self.assertEqual(code, 200, s['name'])
            url, code, info = probe.probe({'type': 'sytra', 'name': 's'})
        self.assertEqual((url, info), ('https://jihat.org/api/v1/jobs', '3 إعلانًا'))

    def test_strong_models(self):
        self.assertNotIn('gemini-2.5-flash', ai.STRONG)  # 404 في كلّ فحص بلغه (سجلّات 8 و9/12/2026)
        self.assertTrue(ai.STRONG)


class Naming(unittest.TestCase):
    FILES = ['jobwatch.py', 'ai.py', 'ai_replay.py', 'due.py', 'probe.py', 'config.public.json', 'README.md', 'اقرأني.md',
             '.github/workflows/jobwatch.yml', '.github/workflows/probe.yml', '.github/workflows/ai-replay.yml',
             'افحص الآن (GitHub).cmd', 'رسالة تجربة (GitHub).cmd', 'السجلّ (GitHub).cmd']

    def test_one_name_and_one_spelling(self):
        for f in self.FILES:
            t = (ROOT /f).read_text(encoding='utf-8')
            for bad in ('بوت الوظائف', 'متتبّع الوظائف', 'متتبع الوظائف', 'jophamabot'):
                self.assertNotIn(bad, t, f)
            # الإملاء القديم لا يبقى إلّا في ترحيل مفاتيح الحالة
            self.assertEqual(t.count('تيلغرام'), 2 if f == 'jobwatch.py' else 0, f)
        self.assertIn('«مراقب الوظائف»', jw.TEST_TEXT)
        guide = (ROOT /'اقرأني.md').read_text(encoding='utf-8')
        self.assertTrue(guide.startswith('# JobWatch · مراقب الوظائف'))
        heads = re.findall(r'^## (.+?)\s*$', guide, re.M)
        self.assertEqual(heads[:6], ['ماذا يفعل', 'أين يعمل ومتى', 'كيف أشغّله وأوقفه', 'أين أسراره',
                                     'ماذا أفعل إذا توقّف', 'ما لا يفعله'])
        self.assertIn(jw.TEST_TEXT, guide)
        self.assertNotIn('\t', guide)


class Pulse(unittest.TestCase):
    def test_heartbeat_on_every_healthy_pulse(self):
        wf = (ROOT /'.github/workflows/jobwatch.yml').read_text(encoding='utf-8')
        save, beat = wf.index('- name: حفظ state.json'), wf.index('- name: نبضة الصحّة')
        self.assertLess(save, beat)  # بعد حفظ الحالة لا قبله
        step = wf[beat: wf.index('\n  wake:')]
        self.assertIn("if: success() && (steps.tg.outputs.mode == 'idle' || steps.scan.outcome == 'success')", step)
        self.assertEqual(wf.count('HEALTHCHECK_URL: ${{ secrets.HEALTHCHECK_URL }}'), 1)

    def test_due(self):
        slots = due.parse_slots(['09:07', '12:07', '15:07', '18:07'])
        at = lambda h, m=0: datetime(2026, 12, 10, h, m)
        self.assertTrue(due.is_due(at(9, 10), slots, datetime(2026, 12, 9, 18, 55)))
        self.assertFalse(due.is_due(at(10, 10), slots, at(9, 12)))
        self.assertFalse(due.is_due(at(2), slots, datetime(2026, 12, 9, 18, 55)))  # نبضات الليل خاملة
        with self.assertRaises(ValueError):
            due.parse_slots(['9h'])


if __name__ == '__main__':
    unittest.main()
