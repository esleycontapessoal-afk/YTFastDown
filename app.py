import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse

from flask import Flask, Response, jsonify, request, send_from_directory, session, stream_with_context
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import stripe
except Exception:
    stripe = None

app = Flask(__name__, static_folder='.', static_url_path='')


def get_allowed_origin(origin_value):
    origin = (origin_value or '').strip()
    if not origin:
        return None
    return origin if origin in ALLOWED_ORIGINS else None


@app.before_request
def handle_cors_preflight():
    if request.method == 'OPTIONS' and request.path.startswith('/api/'):
        allowed_origin = get_allowed_origin(request.headers.get('Origin', ''))
        if not allowed_origin:
            return Response(status=403)

        response = Response(status=204)
        response.headers['Access-Control-Allow-Origin'] = allowed_origin
        response.headers['Vary'] = 'Origin'
        response.headers['Access-Control-Allow-Methods'] = 'GET,POST,OPTIONS'
        response.headers['Access-Control-Allow-Headers'] = 'Content-Type,Authorization'
        response.headers['Access-Control-Allow-Credentials'] = 'true'
        response.headers['Access-Control-Max-Age'] = '86400'
        return response
    return None


@app.after_request
def add_cors_headers(response):
    if request.path.startswith('/api/'):
        allowed_origin = get_allowed_origin(request.headers.get('Origin', ''))
        if allowed_origin:
            response.headers['Access-Control-Allow-Origin'] = allowed_origin
            response.headers['Vary'] = 'Origin'
            response.headers['Access-Control-Allow-Methods'] = 'GET,POST,OPTIONS'
            response.headers['Access-Control-Allow-Headers'] = 'Content-Type,Authorization'
            response.headers['Access-Control-Allow-Credentials'] = 'true'
    return response


def load_env_file(env_path):
    if not os.path.isfile(env_path):
        return

    try:
        with open(env_path, 'r', encoding='utf-8') as env_file:
            for line in env_file:
                raw = line.strip()
                if not raw or raw.startswith('#') or '=' not in raw:
                    continue

                key, value = raw.split('=', 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except Exception:
        return


load_env_file(os.path.join(os.path.dirname(__file__), '.env'))

STRIPE_SECRET_KEY = os.getenv('STRIPE_SECRET_KEY', '').strip()
STRIPE_PRICE_PRO_MONTHLY = os.getenv('STRIPE_PRICE_PRO_MONTHLY', '').strip()
STRIPE_PRODUCT_PRO = os.getenv('STRIPE_PRODUCT_PRO', '').strip()
STRIPE_WEBHOOK_SECRET = os.getenv('STRIPE_WEBHOOK_SECRET', '').strip()
APP_SECRET_KEY = os.getenv('APP_SECRET_KEY', 'change-this-in-production').strip() or 'change-this-in-production'
ALLOWED_ORIGINS_RAW = os.getenv('ALLOWED_ORIGINS', 'http://127.0.0.1:3000,http://localhost:3000').strip()
SESSION_COOKIE_SECURE = os.getenv('SESSION_COOKIE_SECURE', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
ADSENSE_CLIENT = os.getenv('ADSENSE_CLIENT', 'ca-pub-0000000000000000').strip()
ADSENSE_SLOT_HOME = os.getenv('ADSENSE_SLOT_HOME', '1111111111').strip()
ADSENSE_SLOT_PRICING = os.getenv('ADSENSE_SLOT_PRICING', '2222222222').strip()
ADSENSE_SLOT_FOOTER = os.getenv('ADSENSE_SLOT_FOOTER', '3333333333').strip()
SUBSCRIPTIONS_FILE = os.path.join(os.path.dirname(__file__), 'subscriptions.json')
USERS_FILE = os.path.join(os.path.dirname(__file__), 'users.json')
DOWNLOAD_USAGE_FILE = os.path.join(os.path.dirname(__file__), 'download_usage.json')
FREE_DOWNLOAD_LIMIT = 10
RATE_LIMIT_INFO_PER_MINUTE = 20
RATE_LIMIT_DOWNLOAD_PER_MINUTE = 12
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_STATE = {}
ALLOWED_ORIGINS = {origin.strip() for origin in ALLOWED_ORIGINS_RAW.split(',') if origin.strip()}

PREDEFINED_USER_NAMES_BY_EMAIL = {
    'admin@nivelo.com': 'Administrador NIVELO',
    'suporte@nivelo.com': 'Suporte NIVELO',
    'nivelocontatoesuporte@gmail.com': 'Suporte NIVELO'
}

app.config['SECRET_KEY'] = APP_SECRET_KEY
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = SESSION_COOKIE_SECURE

if stripe and STRIPE_SECRET_KEY:
    stripe.api_key = STRIPE_SECRET_KEY


def load_subscriptions():
    if not os.path.isfile(SUBSCRIPTIONS_FILE):
        return {}

    try:
        with open(SUBSCRIPTIONS_FILE, 'r', encoding='utf-8') as file_stream:
            data = json.load(file_stream)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_users():
    if not os.path.isfile(USERS_FILE):
        return {}

    try:
        with open(USERS_FILE, 'r', encoding='utf-8') as file_stream:
            data = json.load(file_stream)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_users(data):
    with open(USERS_FILE, 'w', encoding='utf-8') as file_stream:
        json.dump(data, file_stream, ensure_ascii=False, indent=2)


def save_subscriptions(data):
    with open(SUBSCRIPTIONS_FILE, 'w', encoding='utf-8') as file_stream:
        json.dump(data, file_stream, ensure_ascii=False, indent=2)


def update_subscription_status(email, is_pro):
    normalized_email = normalize_user_email(email)
    if not normalized_email:
        return

    data = load_subscriptions()
    data[normalized_email] = {
        'isPro': bool(is_pro),
        'updatedAt': int(time.time())
    }
    save_subscriptions(data)


def load_download_usage():
    if not os.path.isfile(DOWNLOAD_USAGE_FILE):
        return {}

    try:
        with open(DOWNLOAD_USAGE_FILE, 'r', encoding='utf-8') as file_stream:
            data = json.load(file_stream)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_download_usage(data):
    with open(DOWNLOAD_USAGE_FILE, 'w', encoding='utf-8') as file_stream:
        json.dump(data, file_stream, ensure_ascii=False, indent=2)


def normalize_user_email(email):
    return (email or '').strip().lower()


def resolve_user_name_from_email(email):
    normalized_email = normalize_user_email(email)
    if not normalized_email:
        return 'Usuario'

    if normalized_email in PREDEFINED_USER_NAMES_BY_EMAIL:
        return PREDEFINED_USER_NAMES_BY_EMAIL[normalized_email]

    local_part = normalized_email.split('@')[0] if '@' in normalized_email else normalized_email
    clean = re.sub(r'[._-]+', ' ', local_part).strip()
    title_name = ' '.join(part[:1].upper() + part[1:] for part in clean.split() if part)
    return title_name or 'Usuario'


def get_current_user_email():
    return normalize_user_email(session.get('user_email'))


def build_usage_key(email, remote_addr):
    normalized_email = normalize_user_email(email)
    if normalized_email:
        return f'email:{normalized_email}'

    normalized_ip = (remote_addr or '').strip()
    return f'ip:{normalized_ip or "unknown"}'


def get_download_count(usage_key):
    usage_data = load_download_usage()
    entry = usage_data.get(usage_key) or {}
    count = entry.get('count')
    return count if isinstance(count, int) and count >= 0 else 0


def increment_download_count(usage_key):
    usage_data = load_download_usage()
    entry = usage_data.get(usage_key) if isinstance(usage_data.get(usage_key), dict) else {}
    current_count = entry.get('count')
    safe_count = current_count if isinstance(current_count, int) and current_count >= 0 else 0

    usage_data[usage_key] = {
        'count': safe_count + 1,
        'updatedAt': int(time.time())
    }

    save_download_usage(usage_data)


def get_plan_snapshot(email, remote_addr):
    normalized_email = normalize_user_email(email)
    subscriptions = load_subscriptions()
    is_pro = bool((subscriptions.get(normalized_email) or {}).get('isPro')) if normalized_email else False

    usage_key = build_usage_key(normalized_email, remote_addr)
    downloads_used = get_download_count(usage_key)

    if is_pro:
        return {
            'plan': 'pro',
            'isPro': True,
            'downloadsUsed': downloads_used,
            'downloadsLimit': None,
            'downloadsRemaining': None
        }

    remaining = max(0, FREE_DOWNLOAD_LIMIT - downloads_used)
    return {
        'plan': 'free',
        'isPro': False,
        'downloadsUsed': downloads_used,
        'downloadsLimit': FREE_DOWNLOAD_LIMIT,
        'downloadsRemaining': remaining
    }


def get_authenticated_user_payload():
    email = get_current_user_email()
    if not email:
        return None

    users = load_users()
    entry = users.get(email) if isinstance(users.get(email), dict) else {}
    if not entry:
        return None

    subscriptions = load_subscriptions()
    is_pro = bool((subscriptions.get(email) or {}).get('isPro'))
    return {
        'name': entry.get('name') or resolve_user_name_from_email(email),
        'email': email,
        'isPro': is_pro
    }


def check_rate_limit(bucket, identifier, limit, window_seconds):
    now = time.time()
    bucket_state = RATE_LIMIT_STATE.get(bucket)
    if not isinstance(bucket_state, dict):
        bucket_state = {}
        RATE_LIMIT_STATE[bucket] = bucket_state

    entries = bucket_state.get(identifier)
    if not isinstance(entries, list):
        entries = []

    threshold = now - window_seconds
    entries = [timestamp for timestamp in entries if isinstance(timestamp, (int, float)) and timestamp >= threshold]

    if len(entries) >= limit:
        retry_after = int(max(1, window_seconds - (now - entries[0])))
        bucket_state[identifier] = entries
        return False, retry_after

    entries.append(now)
    bucket_state[identifier] = entries
    return True, 0


def sanitize_filename(name):
    if not isinstance(name, str):
        return 'video'

    cleaned = re.sub(r'[\\/:*?"<>|]+', '', name).strip()
    cleaned = re.sub(r'\s+', ' ', cleaned)
    return (cleaned[:120] or 'video')


def run_yt_dlp(args):
    completed = subprocess.run(
        [sys.executable, '-m', 'yt_dlp', *args],
        capture_output=True,
        text=True,
        check=False,
        encoding='utf-8',
        errors='replace'
    )

    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or '').strip()
        raise RuntimeError(message or 'Falha ao executar yt-dlp.')

    return completed.stdout


def run_yt_dlp_with_exit_code(args):
    completed = subprocess.run(
        [sys.executable, '-m', 'yt_dlp', *args],
        capture_output=True,
        text=True,
        check=False,
        encoding='utf-8',
        errors='replace'
    )
    return completed.returncode, completed.stdout, completed.stderr


def is_likely_youtube_url(value):
    if not value or not isinstance(value, str):
        return False

    trimmed = value.strip()
    if not trimmed:
        return False

    if re.match(r'^[a-zA-Z0-9_-]{11}$', trimmed):
        return True

    normalized = trimmed if trimmed.startswith(('http://', 'https://')) else f'https://{trimmed}'

    try:
        parsed = urlparse(normalized)
        host = (parsed.hostname or '').lower().replace('www.', '')
        return host == 'youtu.be' or 'youtube.com' in host or 'youtube-nocookie.com' in host
    except Exception:
        return False


def normalize_input_url(value):
    trimmed = value.strip()
    if re.match(r'^[a-zA-Z0-9_-]{11}$', trimmed):
        return f'https://www.youtube.com/watch?v={trimmed}'
    if trimmed.startswith(('http://', 'https://')):
        return trimmed
    return f'https://{trimmed}'


def format_duration(total_seconds):
    if not isinstance(total_seconds, (int, float)) or total_seconds < 0:
        return '--:--'

    total_seconds = int(total_seconds)
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60

    if hours > 0:
        return f'{hours:02d}:{minutes:02d}:{seconds:02d}'
    return f'{minutes:02d}:{seconds:02d}'


def format_bytes(size):
    if not isinstance(size, (int, float)) or size <= 0:
        return 'Tamanho desconhecido'

    units = ['B', 'KB', 'MB', 'GB']
    value = float(size)
    index = 0

    while value >= 1024 and index < len(units) - 1:
        value /= 1024
        index += 1

    decimals = 0 if value >= 100 else 1
    return f'{value:.{decimals}f} {units[index]}'


def normalize_video_formats(formats):
    video_candidates = [
        item for item in formats
        if isinstance(item, dict)
        and item.get('vcodec') != 'none'
        and item.get('format_id')
    ]

    video_candidates.sort(
        key=lambda item: (
            item.get('height') or 0,
            item.get('fps') or 0,
            item.get('filesize') or item.get('filesize_approx') or 0
        ),
        reverse=True
    )

    grouped_candidates = {}
    result = []
    seen_format_ids = set()

    for item in video_candidates:
        format_id = item.get('format_id')
        if format_id in seen_format_ids:
            continue

        seen_format_ids.add(format_id)

        height = item.get('height')
        fps = item.get('fps')
        quality = f"{height}p" if height else (item.get('format_note') or 'Vídeo')
        if fps and isinstance(fps, (int, float)) and fps >= 50:
            quality = f"{quality}{int(round(fps))}"

        candidate = {
            'quality': quality,
            'extension': item.get('ext') or 'mp4',
            'size': format_bytes(item.get('filesize') or item.get('filesize_approx')),
            'formatId': format_id,
            'isPro': bool(isinstance(height, (int, float)) and height > 720)
        }

        group_key = candidate['quality']
        current_best = grouped_candidates.get(group_key)

        current_size = item.get('filesize') or item.get('filesize_approx') or 0
        has_audio = 1 if item.get('acodec') != 'none' else 0
        is_mp4 = 1 if candidate['extension'] == 'mp4' else 0

        if current_best is None:
            grouped_candidates[group_key] = {
                'raw_size': current_size,
                'has_audio': has_audio,
                'is_mp4': is_mp4,
                'item': candidate
            }
            continue

        should_replace = (
            (has_audio > current_best['has_audio'])
            or (has_audio == current_best['has_audio'] and is_mp4 > current_best['is_mp4'])
            or (has_audio == current_best['has_audio'] and is_mp4 == current_best['is_mp4'] and current_size > current_best['raw_size'])
        )

        if should_replace:
            grouped_candidates[group_key] = {
                'raw_size': current_size,
                'has_audio': has_audio,
                'is_mp4': is_mp4,
                'item': candidate
            }

    for group in grouped_candidates.values():
        result.append(group['item'])

    def result_sort_key(entry):
        quality = entry.get('quality') or ''
        height_match = re.search(r'(\d+)p', quality)
        height = int(height_match.group(1)) if height_match else 0
        is_without_audio = 1 if '(sem áudio)' in quality else 0
        return (height, -is_without_audio)

    result.sort(key=result_sort_key, reverse=True)

    return result[:14]


def prepare_download_file(video_url, format_id, media_type, title, ext):
    temp_dir = tempfile.mkdtemp(prefix='ytfastdown_')
    output_template = os.path.join(temp_dir, '%(title).120B [%(id)s].%(ext)s')

    args = [
        '--quiet',
        '--no-warnings',
        '--no-playlist',
        '--print',
        'after_move:filepath',
        '-o',
        output_template
    ]

    if media_type == 'video':
        args.extend(['-f', f'{format_id}+bestaudio/best', '--merge-output-format', 'mp4'])
    else:
        args.extend(['-f', format_id])

    args.append(video_url)

    exit_code, stdout, stderr = run_yt_dlp_with_exit_code(args)
    if exit_code != 0:
        details = (stderr or stdout or '').strip().lower()
        shutil.rmtree(temp_dir, ignore_errors=True)
        if 'ffmpeg' in details and ('not found' in details or 'not installed' in details):
            raise RuntimeError('FFmpeg não encontrado. Instale o FFmpeg para juntar vídeo + áudio automaticamente.')
        raise RuntimeError((stderr or stdout or 'Falha ao preparar arquivo para download.').strip())

    output_lines = [line.strip() for line in (stdout or '').splitlines() if line.strip()]
    output_path = next((line for line in reversed(output_lines) if os.path.isfile(line)), None)

    if not output_path:
        files = []
        for root, _, filenames in os.walk(temp_dir):
            for filename in filenames:
                files.append(os.path.join(root, filename))
        files.sort(key=lambda path: os.path.getmtime(path), reverse=True)
        output_path = files[0] if files else None

    if not output_path or not os.path.isfile(output_path):
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise RuntimeError('Não foi possível localizar o arquivo final do download.')

    preferred_ext = 'mp4' if media_type == 'video' else (ext or 'mp3')
    download_name = f"{sanitize_filename(title)}.{preferred_ext}"
    return temp_dir, output_path, download_name


def normalize_audio_formats(formats):
    audio_only = [
        item for item in formats
        if isinstance(item, dict)
        and item.get('vcodec') == 'none'
        and item.get('acodec') != 'none'
        and item.get('format_id')
    ]

    audio_only.sort(key=lambda item: item.get('abr') or 0, reverse=True)

    seen = set()
    result = []

    for item in audio_only:
        abr = f"{round(item.get('abr'))} kbps" if item.get('abr') else 'Áudio'
        if abr in seen:
            continue

        seen.add(abr)
        result.append({
            'quality': abr,
            'extension': item.get('ext') or 'm4a',
            'size': format_bytes(item.get('filesize') or item.get('filesize_approx')),
            'formatId': item.get('format_id'),
            'isPro': False
        })

        if len(result) >= 12:
            break

    return result


@app.get('/')
def root():
    return send_from_directory('.', 'index.html')


@app.get('/api/public-config')
def public_config():
    return jsonify({
        'adsenseClient': ADSENSE_CLIENT,
        'adsenseSlots': {
            'home': ADSENSE_SLOT_HOME,
            'pricing': ADSENSE_SLOT_PRICING,
            'footer': ADSENSE_SLOT_FOOTER
        }
    })


@app.post('/api/auth/login')
def auth_login():
    payload = request.get_json(silent=True) or {}
    email = normalize_user_email(payload.get('email'))
    password = str(payload.get('password') or '')

    if not email or '@' not in email:
        return jsonify({'error': 'Informe um e-mail válido.'}), 400

    if len(password) < 6:
        return jsonify({'error': 'A senha deve ter pelo menos 6 caracteres.'}), 400

    users = load_users()
    now_timestamp = int(time.time())
    record = users.get(email) if isinstance(users.get(email), dict) else None

    if record:
        stored_hash = str(record.get('passwordHash') or '')
        if not stored_hash or not check_password_hash(stored_hash, password):
            return jsonify({'error': 'E-mail ou senha inválidos.'}), 401
    else:
        users[email] = {
            'name': resolve_user_name_from_email(email),
            'passwordHash': generate_password_hash(password),
            'createdAt': now_timestamp,
            'updatedAt': now_timestamp
        }
        save_users(users)
        record = users[email]

    session['user_email'] = email

    subscriptions = load_subscriptions()
    is_pro = bool((subscriptions.get(email) or {}).get('isPro'))
    return jsonify({'user': {'name': record.get('name') or resolve_user_name_from_email(email), 'email': email, 'isPro': is_pro}})


@app.post('/api/auth/logout')
def auth_logout():
    session.pop('user_email', None)
    return jsonify({'ok': True})


@app.get('/api/auth/me')
def auth_me():
    user_payload = get_authenticated_user_payload()
    if not user_payload:
        return jsonify({'error': 'Não autenticado.'}), 401
    return jsonify({'user': user_payload})


@app.get('/api/info')
def api_info():
    source_url = request.args.get('url', '').strip()
    email = get_current_user_email()
    requester_key = build_usage_key(email, request.remote_addr)

    allowed, retry_after = check_rate_limit('info', requester_key, RATE_LIMIT_INFO_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS)
    if not allowed:
        return jsonify({'error': f'Muitas consultas em pouco tempo. Tente novamente em {retry_after}s.'}), 429

    if not is_likely_youtube_url(source_url):
        return jsonify({'error': 'URL inválida. Informe um link do YouTube.'}), 400

    normalized_url = normalize_input_url(source_url)

    try:
        raw = run_yt_dlp(['--no-playlist', '-J', normalized_url])
        data = json.loads(raw)

        formats = data.get('formats') if isinstance(data, dict) else []
        if not isinstance(formats, list):
            formats = []

        payload = {
            'title': data.get('title') or 'Vídeo do YouTube',
            'thumbnail': data.get('thumbnail') or '',
            'duration': format_duration(data.get('duration')),
            'author': data.get('uploader') or data.get('channel') or 'Canal desconhecido',
            'formats': {
                'video': normalize_video_formats(formats),
                'audio': normalize_audio_formats(formats)
            },
            'plan': get_plan_snapshot(email, request.remote_addr)
        }

        if not payload['formats']['video'] and not payload['formats']['audio']:
            return jsonify({'error': 'Nenhum formato disponível para este vídeo.'}), 422

        return jsonify(payload)
    except Exception as error:
        return jsonify({'error': str(error) or 'Falha ao consultar o vídeo.'}), 500


@app.get('/api/download')
def api_download():
    source_url = request.args.get('url', '').strip()
    format_id = request.args.get('formatId', '').strip()
    ext = request.args.get('ext', 'mp4').strip().lower().replace('.', '')
    title = request.args.get('title', 'video').strip()
    media_type = request.args.get('mediaType', 'video').strip().lower()
    email = get_current_user_email()
    requester_key = build_usage_key(email, request.remote_addr)

    allowed, retry_after = check_rate_limit('download', requester_key, RATE_LIMIT_DOWNLOAD_PER_MINUTE, RATE_LIMIT_WINDOW_SECONDS)
    if not allowed:
        return jsonify({'error': f'Muitas tentativas de download em pouco tempo. Tente novamente em {retry_after}s.'}), 429

    if not is_likely_youtube_url(source_url) or not format_id:
        return jsonify({'error': 'Parâmetros inválidos para download.'}), 400

    if not re.match(r'^[a-z0-9]{1,5}$', ext):
        ext = 'mp4'

    if media_type not in ('video', 'audio'):
        media_type = 'video'

    normalized_url = normalize_input_url(source_url)
    plan_snapshot = get_plan_snapshot(email, request.remote_addr)

    if not plan_snapshot['isPro'] and plan_snapshot['downloadsUsed'] >= FREE_DOWNLOAD_LIMIT:
        return jsonify({'error': f'Limite do plano grátis atingido ({FREE_DOWNLOAD_LIMIT} downloads). Faça upgrade para Pro para downloads ilimitados.'}), 403

    try:
        if media_type == 'video' and not plan_snapshot['isPro']:
            raw = run_yt_dlp(['--no-playlist', '-J', normalized_url])
            data = json.loads(raw) if raw else {}
            formats = data.get('formats') if isinstance(data, dict) else []
            if not isinstance(formats, list):
                formats = []

            selected_format = next(
                (item for item in formats if isinstance(item, dict) and str(item.get('format_id')) == str(format_id)),
                None
            )

            selected_height = selected_format.get('height') if selected_format else None
            if isinstance(selected_height, (int, float)) and selected_height > 720:
                return jsonify({'error': 'No plano grátis, downloads de vídeo estão limitados a 720p. Faça upgrade para Pro para liberar 1080p/4K.'}), 403

        temp_dir, file_path, download_name = prepare_download_file(normalized_url, format_id, media_type, title, ext)

        increment_download_count(build_usage_key(email, request.remote_addr))

        def generate_stream():
            try:
                with open(file_path, 'rb') as file_stream:
                    while True:
                        chunk = file_stream.read(64 * 1024)
                        if not chunk:
                            break
                        yield chunk
            finally:
                shutil.rmtree(temp_dir, ignore_errors=True)

        content_type = mimetypes.guess_type(download_name)[0] or 'application/octet-stream'
        content_length = os.path.getsize(file_path)

        headers = {
            'Content-Disposition': f'attachment; filename="{download_name}"',
            'Cache-Control': 'no-store'
        }

        headers['Content-Length'] = str(content_length)

        return Response(
            stream_with_context(generate_stream()),
            headers=headers,
            mimetype=content_type
        )
    except Exception as error:
        return jsonify({'error': str(error) or 'Falha ao gerar download.'}), 500


@app.post('/api/billing/checkout-session')
def create_checkout_session():
    if not stripe:
        return jsonify({'error': 'Stripe SDK não está instalado no servidor.'}), 500

    if not STRIPE_SECRET_KEY:
        return jsonify({'error': 'Configure STRIPE_SECRET_KEY no ambiente.'}), 500

    if not STRIPE_PRICE_PRO_MONTHLY and not STRIPE_PRODUCT_PRO:
        return jsonify({'error': 'Configure STRIPE_PRICE_PRO_MONTHLY (price_...) ou STRIPE_PRODUCT_PRO (prod_...) no ambiente.'}), 500

    payload = request.get_json(silent=True) or {}
    origin = str(payload.get('origin') or '').strip()
    customer_email = get_current_user_email()
    if not customer_email:
        return jsonify({'error': 'Faça login para assinar o plano Pro.'}), 401

    normalized_email = customer_email

    if not origin or not origin.startswith(('http://', 'https://')):
        request_origin = request.headers.get('Origin', '').strip()
        if request_origin.startswith(('http://', 'https://')):
            origin = request_origin
        else:
            origin = request.host_url.rstrip('/')

    try:
        line_items = None
        if STRIPE_PRICE_PRO_MONTHLY:
            line_items = [
                {
                    'price': STRIPE_PRICE_PRO_MONTHLY,
                    'quantity': 1
                }
            ]
        else:
            line_items = [
                {
                    'price_data': {
                        'currency': 'brl',
                        'recurring': {'interval': 'month'},
                        'unit_amount': 1990,
                        'product': STRIPE_PRODUCT_PRO
                    },
                    'quantity': 1
                }
            ]

        session = stripe.checkout.Session.create(
            mode='subscription',
            line_items=line_items,
            success_url=f'{origin}/?checkout=success',
            cancel_url=f'{origin}/?checkout=cancel',
            customer_email=customer_email,
            client_reference_id=normalized_email if normalized_email else None,
            metadata={
                'plan': 'pro_monthly',
                'customer_email': normalized_email
            }
        )
        return jsonify({'url': session.url})
    except Exception as error:
        return jsonify({'error': str(error) or 'Falha ao criar sessão de pagamento.'}), 500


@app.get('/api/billing/health')
def billing_health():
    return jsonify({
        'stripeSdkInstalled': bool(stripe),
        'hasSecretKey': bool(STRIPE_SECRET_KEY),
        'hasPriceOrProduct': bool(STRIPE_PRICE_PRO_MONTHLY or STRIPE_PRODUCT_PRO),
        'hasWebhookSecret': bool(STRIPE_WEBHOOK_SECRET)
    })


@app.get('/api/billing/subscription-status')
def get_subscription_status():
    email = get_current_user_email()
    if not email:
        return jsonify({'error': 'Não autenticado.'}), 401

    data = load_subscriptions()
    entry = data.get(email) or {}
    return jsonify({'email': email, 'isPro': bool(entry.get('isPro'))})


@app.get('/api/plan-status')
def get_plan_status():
    email = get_current_user_email()
    return jsonify(get_plan_snapshot(email, request.remote_addr))


@app.post('/api/billing/webhook')
def stripe_webhook():
    if not stripe:
        return jsonify({'error': 'Stripe SDK não está instalado no servidor.'}), 500

    if not STRIPE_WEBHOOK_SECRET:
        return jsonify({'error': 'Configure STRIPE_WEBHOOK_SECRET no ambiente.'}), 500

    payload = request.get_data(cache=False, as_text=False)
    signature = request.headers.get('Stripe-Signature', '')

    try:
        event = stripe.Webhook.construct_event(payload, signature, STRIPE_WEBHOOK_SECRET)
    except Exception as error:
        return jsonify({'error': f'Webhook inválido: {str(error)}'}), 400

    event_type = event.get('type')
    data_object = (event.get('data') or {}).get('object') or {}

    try:
        if event_type == 'checkout.session.completed':
            customer_email = (
                (data_object.get('metadata') or {}).get('customer_email')
                or data_object.get('customer_email')
                or data_object.get('client_reference_id')
            )
            update_subscription_status(customer_email, True)

        elif event_type == 'customer.subscription.deleted':
            customer_details = data_object.get('customer_details') or {}
            customer_email = customer_details.get('email')
            update_subscription_status(customer_email, False)

    except Exception:
        return jsonify({'received': True}), 200

    return jsonify({'received': True}), 200


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=3000, debug=False)
