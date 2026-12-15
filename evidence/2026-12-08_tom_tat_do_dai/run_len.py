"""Summary pipeline on contracts of growing length, real model (Qwen3-8B-AWQ on Kaggle), no cache.
Finds the length at which a summary starts to fail. Usage: python run_len.py <label> <len1> <len2> ..."""
import json, os, sys, time
from pathlib import Path
REPO = Path(r'D:/Program Files/Contract_DL')
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
for line in (REPO / '.env').read_text(encoding='utf-8').splitlines():
    line = line.strip()
    if line and not line.startswith('#') and '=' in line:
        k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.sqlite_test_settings'
os.environ['SUMMARY_CACHE_DIR'] = str(HERE / ('cache_' + sys.argv[1] + time.strftime('%H%M%S')))
import django; django.setup()
sys.stdout.reconfigure(encoding='utf-8')
from ai.ai_summary.services import summary_service as pipeline, llm_service as llm

TOPICS = ['bảo trì máy chủ', 'sao lưu dữ liệu', 'hỗ trợ người dùng', 'cập nhật phần mềm', 'giám sát an ninh mạng',
          'đào tạo nhân sự', 'kiểm thử hệ thống', 'quản lý tài khoản', 'báo cáo định kỳ', 'xử lý sự cố']


def article(n):
    topic = TOPICS[n % len(TOPICS)]
    money = f'{(n * 7 % 90 + 10) * 1_000_000:,}'.replace(',', '.')
    day, month = n % 28 + 1, n % 12 + 1
    return '\n'.join([
        f'Điều {n}. Hạng mục {topic} (phần {n})',
        f'{n}.1. Bên B thực hiện hạng mục {topic} cho hệ thống của Bên A theo phụ lục kỹ thuật số {n}, bảo đảm thời gian phản hồi '
        f'không quá {n % 8 + 2} giờ làm việc kể từ khi nhận yêu cầu qua cổng hỗ trợ.',
        f'{n}.2. Chi phí của hạng mục này là {money} đồng, thanh toán một lần trong vòng {n % 20 + 10} ngày kể từ ngày hai bên ký '
        f'biên bản nghiệm thu hạng mục, hạn nghiệm thu chậm nhất ngày {day:02d}/{month:02d}/2026.',
        f'{n}.3. Nếu Bên B chậm thực hiện, Bên B chịu phạt {n % 5 + 1}% giá trị hạng mục cho mỗi tuần chậm, tổng mức phạt không '
        f'vượt quá 8% giá trị phần nghĩa vụ bị vi phạm; Bên A có quyền khấu trừ vào khoản thanh toán kế tiếp.',
        f'{n}.4. Hai bên lập biên bản ghi nhận kết quả, mỗi bên giữ một bản; tài liệu hướng dẫn vận hành được bàn giao kèm theo.'])


def contract(target):
    head = ['CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM', 'HỢP ĐỒNG DỊCH VỤ CÔNG NGHỆ THÔNG TIN', f'Số: HD-LEN-{target}',
            f'Mã tra cứu: {time.strftime("%Y%m%d%H%M%S")}',
            'Bên A (bên sử dụng dịch vụ): Công ty TNHH Minh An, mã số thuế 0101234567, đại diện: Ông Trần Văn Minh.',
            'Bên B (bên cung cấp dịch vụ): Công ty Cổ phần Công nghệ Sao Việt, mã số thuế 0309876543, đại diện: Bà Lê Thu Hà.',
            'Điều 1. Giá trị và thời hạn hợp đồng',
            'Tổng giá trị hợp đồng là 2.400.000.000 đồng (đã gồm thuế GTGT). Hợp đồng có hiệu lực từ ngày 01/01/2026 đến hết ngày 31/12/2027.']
    text, n = '\n'.join(head), 2
    while len(text) < target:
        text += '\n' + article(n); n += 1
    return text


def run_one(target):
    was_idle = idle()
    text = contract(target)
    t = time.monotonic()
    try:
        body = pipeline.summarize(text, None, True)
        row = dict(chars=len(text), ok=True, chunks=body['chunks'], seconds=round(time.monotonic() - t, 1),
                   omitted=len(body.get('omitted') or []), has_total='2.400.000.000' in body['summary'],
                   has_end='31/12/2027' in body['summary'], server_idle_before=was_idle)
    except Exception as e:
        row = dict(chars=len(text), ok=False, seconds=round(time.monotonic() - t, 1), error=repr(e)[:200],
                   server_idle_before=was_idle)
    print(json.dumps(row, ensure_ascii=False), flush=True)
    return row


if '--check' in sys.argv:
    print('connected:', llm.is_connected(), '| CHUNK_CHARS:', pipeline.CHUNK_CHARS, '| parallel:', pipeline.workers(),
          '| timeout:', os.getenv('SUMMARY_LLM_TIMEOUT', '180')); sys.exit()
import requests


def idle(limit=600):
    url = os.environ['SUMMARY_LLM_URL'].rstrip('/').removesuffix('/v1') + '/metrics'
    end = time.time() + limit
    while time.time() < end:
        try:
            text = requests.get(url, headers={'ngrok-skip-browser-warning': '1'}, timeout=20).text
            busy = sum(float(l.split()[-1]) for l in text.splitlines()
                       if l.startswith(('vllm:num_requests_running{', 'vllm:num_requests_waiting{')))
            if busy == 0:
                return True
        except Exception:
            pass
        time.sleep(5)
    return False


rows = []
for spec in sys.argv[2:]:
    target, _, times = spec.partition('x')
    for _ in range(int(times or 1)):
        rows.append(run_one(int(target)))
(HERE / f'report_{sys.argv[1]}.json').write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')

