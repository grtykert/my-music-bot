import os
import re
import sys
import shutil
import tempfile
import telebot
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, InputMediaAudio
from telebot.apihelper import ApiTelegramException
import yt_dlp
try:
  from yt_dlp.version import __version__ as YT_DLP_VERSION
except Exception:
  YT_DLP_VERSION = "unknown"
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, parse_qsl, urlencode, quote, urljoin
from html import unescape, escape as esc
import hmac
import hashlib
import time
import json
import unicodedata
import random
import subprocess
import mimetypes
import requests
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from PIL import Image
import static_ffmpeg
static_ffmpeg.add_paths()
try:
    import lyrics_aligner
except Exception as _aligner_error:
    lyrics_aligner = None
    print(f"Модуля lyrics_aligner нет ({_aligner_error!r}) — выравнивание пойдёт через faster-whisper")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
class DummyHandler(BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"
  _response_started = False
  def _send_bytes(self, status, body, content_type, extra_headers=None):
    self._response_started = True
    self.send_response(status)
    self.send_header("Content-Type", content_type)
    self.send_header("Cache-Control", "no-store")
    self.send_header("Content-Length", str(len(body)))
    if extra_headers:
      for key, value in extra_headers.items():
        self.send_header(key, value)
    self.end_headers()
    if self.command != "HEAD":
      self.wfile.write(body)
  def _send_json(self, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    self._send_bytes(status, body, "application/json; charset=utf-8")
  def do_GET(self):
    parsed = urlparse(self.path)
    if parsed.path in ("/", "/index.html"):
      index_path = os.path.join(BASE_DIR, "index.html")
      try:
        with open(index_path, "rb") as f:
          self._send_bytes(200, f.read(), "text/html; charset=utf-8")
      except OSError:
        self._send_json(404, {"error": "index.html не найден"})
      return
    if parsed.path in ("/healthz", "/health"):
      self._send_json(200, {"ok": True})
      return
    try:
      if parsed.path == "/api/data":
        handle_miniapp_get_data(self)
        return
      if parsed.path == "/api/search":
        handle_miniapp_search(self, parse_qs(parsed.query))
        return
      if parsed.path == "/api/stream":
        handle_miniapp_stream(self, parse_qs(parsed.query))
        return
      if parsed.path == "/api/lyrics":
        handle_miniapp_lyrics(self, parse_qs(parsed.query))
        return
      if parsed.path == "/api/lyrics/align":
        handle_miniapp_lyrics_align(self, parse_qs(parsed.query))
        return
      if parsed.path == "/api/lyrics/transcribe/status":
        handle_miniapp_transcription_status(self, parse_qs(parsed.query))
        return
    except Exception as e:
      print(f"Ошибка GET {parsed.path}: {e!r}")
      if not self._response_started:
        try:
          self._send_json(500, {"error": "Внутренняя ошибка сервера"})
        except Exception:
          pass
      return
    self._send_json(404, {"error": "Не найдено"})
  def do_POST(self):
    parsed = urlparse(self.path)
    if not parsed.path.startswith("/api/"):
      self._send_json(404, {"error": "Не найдено"})
      return
    try:
      length = int(self.headers.get("Content-Length", "0"))
      if length <= 0 or length > 256 * 1024:
        self._send_json(400, {"error": "Некорректный размер запроса"})
        return
      payload = json.loads(self.rfile.read(length).decode("utf-8"))
      if not isinstance(payload, dict):
        raise ValueError("Ожидался JSON-объект")
    except Exception as e:
      print(f"Некорректный запрос к API Mini App: {e}")
      self._send_json(400, {"error": "Некорректный запрос"})
      return
    try:
      handle_miniapp_post(self, parsed.path, payload)
    except Exception as e:
      print(f"Ошибка API Mini App {parsed.path}: {e!r}")
      if not self._response_started:
        try:
          self._send_json(500, {"error": "Внутренняя ошибка сервера"})
        except Exception:
          pass
  def do_HEAD(self):
    parsed = urlparse(self.path)
    if parsed.path in ("/", "/index.html"):
      index_path = os.path.join(BASE_DIR, "index.html")
      try:
        size = os.path.getsize(index_path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(size))
        self.end_headers()
      except OSError:
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()
      return
    if parsed.path in ("/healthz", "/health"):
      self.send_response(200)
      self.send_header("Content-Length", "0")
      self.end_headers()
      return
    if parsed.path == "/api/stream":
      try:
        handle_miniapp_stream(self, parse_qs(parsed.query))
      except Exception as e:
        print(f"Ошибка HEAD stream: {e!r}")
      return
    self.send_response(404)
    self.send_header("Content-Length", "0")
    self.end_headers()
  def log_message(self, format, *args):
    return
def run_dummy_server():
  port = int(os.environ.get("PORT", 10000))
  ThreadingHTTPServer(("0.0.0.0", port), DummyHandler).serve_forever()
threading.Thread(target=run_dummy_server, daemon=True).start()
API_TOKEN = os.environ.get("BOT_TOKEN")
if not API_TOKEN:
  print("❌ Ошибка: Не задана переменная окружения BOT_TOKEN!")
  sys.exit(1)
WEB_APP_URL_RAW = os.environ.get("WEB_APP_URL", "").strip().strip('"').strip("'").rstrip("/")
_web_app_parsed = urlparse(WEB_APP_URL_RAW)
WEB_APP_URL = (
  WEB_APP_URL_RAW
  if _web_app_parsed.scheme == "https"
  and _web_app_parsed.hostname
  and not any(char.isspace() for char in WEB_APP_URL_RAW)
  else ""
)
if WEB_APP_URL:
  print(f"✅ Mini App URL настроен: {WEB_APP_URL}")
else:
  print("⚠️ WEB_APP_URL отсутствует или некорректен. Кнопка Mini App будет скрыта.")
BACKUP_CHANNEL_ID = int(os.environ.get("BACKUP_CHANNEL_ID", -1004445455425))
ADMIN_ID = int(os.environ.get("ADMIN_ID", 5378591975))
REQUIRED_CHANNEL = os.environ.get("REQUIRED_CHANNEL", os.environ.get("REQUIRED_CHANNEL_ID", "-1004362385382")).strip()
INVITE_URL = os.environ.get("INVITE_URL", "https://t.me/+8JYfdTy2YhE0NDJi")
bot = telebot.TeleBot(API_TOKEN)
tracks_cache = {}
tracks_cache_lock = threading.Lock()
query_store = {}
query_store_lock = threading.Lock()
search_results_cache = {}
search_cache_lock = threading.Lock()
SEARCH_CACHE_TTL = 180
stream_url_cache = {}
stream_cache_lock = threading.Lock()
STREAM_CACHE_TTL = 1800
inline_tracks_cache = {}
original_queries = {}
waiting_for_custom_stars = set()
# payer_id -> {"days": int|None, "recipient_id": int|None}; ждём ввод получателя подарка
waiting_for_gift_recipient = {}
# token -> исходный запрос для кнопки "распознать из аудио" в /lyrics
pending_transcribe_queries = {}
pending_transcribe_lock = threading.Lock()
sub_check_cache = {}
SUB_CACHE_TTL = 120
active_users = {}
stats_data = {"total_downloads": 0}
audio_cache = {}
user_settings = {}
backup_msg_id = None
data_lock = threading.Lock()
stats_lock = threading.Lock()
users_offset = 0
download_slots = threading.Semaphore(2)
AUDIO_CACHE_MAX = 2000
def trim_dict(d, limit):
  while len(d) > limit:
    try:
      d.pop(next(iter(d)), None)
    except (StopIteration, RuntimeError):
      break
def cache_audio(url, file_id):
  if not url or not file_id:
    return
  audio_cache[url] = file_id
  trim_dict(audio_cache, AUDIO_CACHE_MAX)
VIP_PLANS = {
  7: {"stars": 50, "title": "VIP на 1 неделю"},
  30: {"stars": 150, "title": "VIP на 1 месяц"},
}
VIP_THEMES = ("cyberpunk", "gold", "glass", "oled")
ALL_THEMES = ("default",) + VIP_THEMES
VIP_EFFECTS = ("bassboost", "8d", "slowed", "nightcore")
# Напоминание об истечении VIP: за N дней, один раз на конкретный срок действия
VIP_REMINDER_DAYS = 3
VIP_REMINDER_CHECK_INTERVAL = 3600
# Полная транскрипция аудио (faster-whisper) — только если текста нет ни в одной базе
# По умолчанию base: на бесплатном Render всего 512 МБ RAM, small может не влезть.
# На инстансе побольше точности даст WHISPER_MODEL=small в переменных окружения.
WHISPER_TRANSCRIBE_MODEL = os.environ.get("WHISPER_MODEL", "base").strip() or "base"
WHISPER_TRANSCRIBE_DEVICE = os.environ.get("WHISPER_DEVICE", "cpu").strip() or "cpu"
WHISPER_TRANSCRIBE_COMPUTE = os.environ.get("WHISPER_COMPUTE_TYPE", "int8").strip() or "int8"
TRANSCRIBE_MAX_DURATION = int(os.environ.get("TRANSCRIBE_MAX_DURATION", "1200") or 1200)
EFFECT_NAMES = {
  "bassboost": "Bass Boost",
  "8d": "8D Audio",
  "slowed": "Slowed & Reverb",
  "nightcore": "Nightcore",
}
EFFECT_FILTERS = {
  "bassboost": "bass=g=10,alimiter=limit=0.95",
  "8d": "apulsator=mode=sine:hz=0.125",
  "slowed": "aresample=44100,asetrate=37485,aresample=44100,aecho=0.8:0.88:60:0.4",
  "nightcore": "aresample=44100,asetrate=55125,aresample=44100",
}
def max_search_limit(user_id):
  return 50 if is_user_vip(user_id) else 25
def is_user_vip(user_id):
  uid = str(user_id)
  settings = user_settings.get(uid)
  if not isinstance(settings, dict):
    return False
  try:
    return float(settings.get("vip_expires", 0)) > time.time()
  except (TypeError, ValueError):
    return False
def get_vip_expires(user_id):
  settings = user_settings.get(str(user_id))
  if not isinstance(settings, dict):
    return 0
  try:
    return float(settings.get("vip_expires", 0))
  except (TypeError, ValueError):
    return 0
def format_vip_status(user_id):
  expires = get_vip_expires(user_id)
  if expires > time.time():
    return "👑 VIP активен до " + time.strftime("%d.%m.%Y %H:%M", time.localtime(expires))
  return "❌ VIP не активен"
def set_vip_status(user_id, duration_days=None, remove=False):
  uid = str(user_id)
  if uid not in user_settings or not isinstance(user_settings[uid], dict):
    user_settings[uid] = {"search_limit": 10}
  settings = user_settings[uid]
  if remove:
    settings["vip_expires"] = 0
    settings.pop("vip_reminded_expires", None)
    settings["theme"] = "default"
    settings["search_limit"] = min(int(settings.get("search_limit", 10)), 25)
  elif duration_days:
    base = max(time.time(), get_vip_expires(uid))
    settings["vip_expires"] = base + duration_days * 24 * 60 * 60
  save_all_data()
  return settings.get("vip_expires", 0)
def vip_renewal_keyboard():
  markup = InlineKeyboardMarkup(row_width=1)
  markup.add(
    InlineKeyboardButton("👑 Продлить на 1 неделю — 50 ⭐", callback_data="buy_vip_7"),
    InlineKeyboardButton("👑 Продлить на 1 месяц — 150 ⭐", callback_data="buy_vip_30"),
    InlineKeyboardButton("🎁 Подарить VIP другу", callback_data="gift_vip"),
  )
  return markup
def send_vip_expiry_reminder(user_id, expires):
  days_left = max(1, int((expires - time.time() + 86399) // 86400))
  ends = time.strftime("%d.%m.%Y %H:%M", time.localtime(expires))
  word = "день" if days_left == 1 else "дня" if days_left < 5 else "дней"
  bot.send_message(
    int(user_id),
    f"⏳ **VIP заканчивается через {days_left} {word}**\n\n"
    f"Текущий VIP действует до: **{ends}**\n\n"
    "Продли подписку, чтобы не потерять доступ к VIP-темам, эффектам и остальным функциям. "
    "Покупка продлевает уже активный VIP — оставшиеся дни не сгорают.",
    parse_mode="Markdown",
    reply_markup=vip_renewal_keyboard(),
  )
def check_vip_reminders():
  """Один раз на каждый срок действия: если до конца VIP <= VIP_REMINDER_DAYS."""
  now = time.time()
  horizon = now + VIP_REMINDER_DAYS * 24 * 60 * 60
  for uid, settings in list(user_settings.items()):
    if not isinstance(settings, dict):
      continue
    try:
      expires = float(settings.get("vip_expires", 0) or 0)
    except (TypeError, ValueError):
      continue
    if expires <= now or expires > horizon:
      continue
    # Уже напоминали именно про этот срок (продление меняет expires — напомним заново)
    if settings.get("vip_reminded_expires") == expires:
      continue
    try:
      send_vip_expiry_reminder(uid, expires)
    except Exception as e:
      print(f"Не удалось отправить напоминание VIP пользователю {uid}: {e!r}")
      continue
    settings["vip_reminded_expires"] = expires
    request_save()
def vip_reminder_loop():
  while True:
    try:
      check_vip_reminders()
    except Exception as e:
      print(f"Ошибка проверки истечения VIP: {e!r}")
    time.sleep(VIP_REMINDER_CHECK_INTERVAL)
def is_admin(message):
  return message.from_user is not None and message.from_user.id == ADMIN_ID
def check_user_subscription(user_id):
  if is_user_vip(user_id):
    return True
  cached = sub_check_cache.get(user_id)
  if cached and time.time() - cached < SUB_CACHE_TTL:
    return True
  try:
    member = bot.get_chat_member(REQUIRED_CHANNEL, user_id)
    status = getattr(member, "status", "left")
    print(f"Проверка подписки: user_id={user_id}, group={REQUIRED_CHANNEL}, status={status}")
    ok = status in ("creator", "administrator", "member") or (
      status == "restricted" and bool(getattr(member, "is_member", False))
    )
    if ok:
      sub_check_cache[user_id] = time.time()
      trim_dict(sub_check_cache, 5000)
    return ok
  except Exception as e:
    print(f"Ошибка проверки подписки для user_id={user_id} в {REQUIRED_CHANNEL}: {e}")
    return False
def send_subscription_prompt(chat_id):
  markup = InlineKeyboardMarkup()
  markup.row(InlineKeyboardButton("📢 Подписаться на группу", url=INVITE_URL))
  markup.row(InlineKeyboardButton("🔄 Я подписался", callback_data="check_sub"))
  markup.row(InlineKeyboardButton("👑 Купить VIP (без подписки)", callback_data="show_vip"))
  bot.send_message(
    chat_id,
    f"❌ **Доступ ограничен!**\n\nЧтобы пользоваться ботом и искать музыку, необходимо подписаться на нашу группу: {INVITE_URL}\n\nПосле подписки нажмите кнопку ниже:\n\n*Или купите VIP, чтобы отключить это требование на время подписки!*",
    reply_markup=markup,
    parse_mode="Markdown"
  )
_last_admin_report = 0
_report_lock = threading.Lock()
def report_error(context, error):
  global _last_admin_report
  print(f"❌ {context}: {error!r}")
  with _report_lock:
    now = time.time()
    if now - _last_admin_report < 10:
      return
    _last_admin_report = now
  try:
    bot.send_message(ADMIN_ID, f"⚠️ {context}\n{repr(error)[:600]}")
  except Exception:
    pass
def explain_error(error):
  text = str(error).lower()
  if "429" in text or "403" in text or "sign in" in text or "confirm you" in text:
    return "Источник временно блокирует запросы. Попробуй позже."
  if "geo" in text or "not available" in text or "blocked" in text or "private" in text or "premium" in text:
    return "Трек недоступен (закрыт, платный или ограничен по региону)."
  if "client id" in text or "client_id" in text:
    return "Сервис обновляется, попробуй позже."
  if "no space" in text or "too large" in text:
    return "Файл слишком большой."
  return ""
def prepare_telegram_thumbnail(image_filename):
  if not image_filename or not os.path.exists(image_filename):
    return None
  thumbnail_filename = os.path.splitext(image_filename)[0] + "_telegram.jpg"
  max_thumbnail_size = 200 * 1024
  try:
    with Image.open(image_filename) as image:
      image = image.convert("RGB")
      image.thumbnail((320, 320), Image.LANCZOS)
      quality = 85
      while True:
        image.save(thumbnail_filename, "JPEG", quality=quality, optimize=True)
        if os.path.getsize(thumbnail_filename) <= max_thumbnail_size:
          return thumbnail_filename
        if quality > 40:
          quality -= 10
        else:
          width, height = image.size
          if max(width, height) <= 160:
            break
          image = image.resize(
            (max(1, int(width * 0.85)), max(1, int(height * 0.85))),
            Image.LANCZOS
          )
          quality = 70
    if os.path.exists(thumbnail_filename):
      os.remove(thumbnail_filename)
  except Exception as e:
    print(f"Ошибка подготовки обложки для Telegram: {e}")
    if os.path.exists(thumbnail_filename):
      try:
        os.remove(thumbnail_filename)
      except Exception:
        pass
  return None
def get_track_thumbnail(info, audio_filename):
  base_name = os.path.splitext(audio_filename)[0]
  for ext in (".jpg", ".jpeg", ".png", ".webp"):
    candidate = base_name + ext
    if os.path.exists(candidate):
      prepared = prepare_telegram_thumbnail(candidate)
      if prepared:
        return candidate, prepared
  thumbnail_url = info.get("thumbnail")
  if not thumbnail_url:
    thumbnails = info.get("thumbnails") or []
    for item in reversed(thumbnails):
      if item.get("url"):
        thumbnail_url = item["url"]
        break
  if thumbnail_url:
    downloaded_thumb = base_name + "_source_thumb"
    try:
      request = urllib.request.Request(
        thumbnail_url,
        headers={"User-Agent": "Mozilla/5.0"}
      )
      with urllib.request.urlopen(request, timeout=15) as response:
        data = response.read(8 * 1024 * 1024 + 1)
      if len(data) > 8 * 1024 * 1024:
        raise ValueError("Обложка слишком большая")
      with open(downloaded_thumb, "wb") as image_file:
        image_file.write(data)
      prepared = prepare_telegram_thumbnail(downloaded_thumb)
      if prepared:
        return downloaded_thumb, prepared
      os.remove(downloaded_thumb)
    except Exception as e:
      print(f"Не удалось получить обложку по URL: {e}")
      if os.path.exists(downloaded_thumb):
        try:
          os.remove(downloaded_thumb)
        except Exception:
          pass
  print(f"⚠️ Для трека «{info.get('title', 'Без названия')}» обложка не найдена")
  return None, None
def compress_audio_if_needed(input_filename, thumbnail_filename=None, max_size_mb=48):
  if not input_filename or not os.path.exists(input_filename):
    return input_filename
  file_size_mb = os.path.getsize(input_filename) / (1024 * 1024)
  if file_size_mb <= max_size_mb:
    return input_filename
  print(f"⚠️ Файл весит {file_size_mb:.1f} МБ. Сжимаем до 128k с сохранением обложки...")
  output_filename = os.path.splitext(input_filename)[0] + "_compressed.mp3"
  cmd = ["ffmpeg", "-y", "-i", input_filename]
  if thumbnail_filename and os.path.exists(thumbnail_filename):
    cmd += [
      "-i", thumbnail_filename,
      "-map", "0:a:0",
      "-map", "1:v:0",
      "-c:v", "copy",
      "-metadata:s:v", "title=Album cover",
      "-metadata:s:v", "comment=Cover (front)",
      "-disposition:v", "attached_pic"
    ]
  else:
    cmd += ["-map", "0:a:0", "-map", "0:v?", "-c:v", "copy"]
  cmd += [
    "-c:a", "libmp3lame",
    "-b:a", "128k",
    "-id3v2_version", "3",
    output_filename
  ]
  try:
    subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    if os.path.exists(output_filename) and os.path.getsize(output_filename) > 0:
      os.remove(input_filename)
      return output_filename
  except Exception as e:
    print(f"Ошибка сжатия через ffmpeg: {e}")
  return input_filename
def ensure_telegram_audio(input_filename):
  if not input_filename or not os.path.exists(input_filename):
    return input_filename
  if input_filename.lower().endswith((".mp3", ".m4a")):
    return input_filename
  output_filename = os.path.splitext(input_filename)[0] + "_conv.mp3"
  cmd = [
    "ffmpeg", "-y", "-i", input_filename,
    "-vn", "-c:a", "libmp3lame", "-b:a", "160k",
    "-id3v2_version", "3", output_filename
  ]
  subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=300)
  if os.path.exists(output_filename) and os.path.getsize(output_filename) > 0:
    try:
      os.remove(input_filename)
    except OSError:
      pass
    return output_filename
  raise RuntimeError("ffmpeg не создал mp3")
def apply_audio_effect(input_filename, effect):
  flt = EFFECT_FILTERS.get(effect)
  if not flt or not input_filename or not os.path.exists(input_filename):
    return input_filename
  output_filename = os.path.splitext(input_filename)[0] + f"_fx_{effect}.mp3"
  cmd = [
    "ffmpeg", "-y", "-i", input_filename,
    "-vn", "-af", flt,
    "-c:a", "libmp3lame", "-b:a", "192k",
    "-id3v2_version", "3",
    output_filename
  ]
  subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=300)
  if os.path.exists(output_filename) and os.path.getsize(output_filename) > 0:
    try:
      os.remove(input_filename)
    except OSError:
      pass
    return output_filename
  raise RuntimeError("ffmpeg не создал файл с эффектом")
def ydl_download_audio(track_url, outtmpl):
  cookies = _yt_cookie_file()
  base = {
    "format": "bestaudio[protocol^=http]/bestaudio/best",
    "outtmpl": outtmpl,
    "writethumbnail": True,
    "quiet": True,
    "no_warnings": True,
    "noprogress": True,
    "noplaylist": True,
    "socket_timeout": 15,
    "retries": 2,
    "extractor_retries": 2,
    "geo_bypass": True,
  }
  if cookies:
    base["cookiefile"] = cookies
  attempts = [
    {**base, "postprocessors": [
      {"key": "FFmpegThumbnailsConvertor", "format": "jpg"},
      {"key": "EmbedThumbnail"},
    ]},
    {**base, "postprocessors": [
      {"key": "FFmpegThumbnailsConvertor", "format": "jpg"},
    ]},
    {**base, "writethumbnail": False, "format": "bestaudio/best"},
  ]
  last_error = None
  for opts in attempts:
    try:
      with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(track_url, download=True)
        filename = ydl.prepare_filename(info)
        if filename and os.path.exists(filename):
          return info, filename
        raise RuntimeError("Файл после загрузки не найден")
    except Exception as e:
      last_error = e
      print(f"Попытка загрузки не удалась ({track_url}): {e!r}")
  raise last_error
def prepare_track_file(track_url, workdir, effect="none"):
  info, audio_filename = ydl_download_audio(track_url, os.path.join(workdir, "track_%(id)s.%(ext)s"))
  _original_thumb, thumbnail_filename = get_track_thumbnail(info, audio_filename)
  if effect != "none":
    audio_filename = apply_audio_effect(audio_filename, effect)
  else:
    audio_filename = ensure_telegram_audio(audio_filename)
  audio_filename = compress_audio_if_needed(audio_filename, thumbnail_filename)
  return info, audio_filename, thumbnail_filename
def count_download():
  with stats_lock:
    stats_data["total_downloads"] = stats_data.get("total_downloads", 0) + 1
  request_save()
def _http_json(url, timeout=8):
  request = urllib.request.Request(url, headers={"User-Agent": "TelegramMusicBot/1.0"})
  try:
    with urllib.request.urlopen(request, timeout=timeout) as response:
      raw = response.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
      raise ValueError("Ответ сервиса текстов превышает 4 МБ")
    return json.loads(raw.decode("utf-8"))
  except urllib.error.HTTPError as e:
    # Раньше HTTP-ошибки внешних баз (403/404/429 от LRCLIB и др.) глотались
    # молча: в Render-логе было не видно, что внешняя база вообще отказала.
    try:
      _host = urlparse(url).hostname or ""
    except Exception:
      _host = ""
    print(f"[LYRICS-HTTP] {_host} HTTP {e.code}")
    return None
  except Exception as e:
    print(f"Ошибка запроса текста песни: {e}")
    return None
def _clean_lyrics_text(value):
  """Убирает шум видеозаголовков, фиты, продюсерские теги и эмодзи."""
  value = unescape(str(value or ""))
  # Сначала удаляем отдельные рекламные пометки, не трогая обычные скобки в названии.
  promo = r"official(?:\s+(?:music\s+)?(?:video|audio|visualizer))?|lyrics?(?:\s+video)?|audio|video|hd|4k|hq|full\s+album"
  value = re.sub(rf"(?i)\s*[\[(](?:{promo})[^\])]*[\])]", " ", value)
  value = re.sub(rf"(?i)\s*[-–—|·]?\s*(?:{promo})\s*$", "", value)
  # Treat common speed/effect labels as version metadata when searching lyrics.
  version_tags = r"(?:super|ultra|very)\s*slowed|slowed(?:\s*(?:(?:\+|&|and)\s*)?reverb)?|(?:sped|speed)[\s-]*up|nightcore|daycore|bass\s*boosted|8d(?:\s*audio)?"
  value = re.sub(rf"(?i)\s*[\[(]\s*(?:{version_tags})\s*[\])]", " ", value)
  value = re.sub(rf"(?i)\b(?:{version_tags})\b", " ", value)
  value = re.sub(r"(?i)\b(?:prod\.?|produced\s+by)\s+.*$", "", value)
  value = re.sub(r"(?i)\s+(?:ft\.?|feat\.?|featuring)\s+.+$", "", value)
  # Эмодзи/символьные глифы и невидимые ZWJ/вариационные селекторы.
  value = "".join(
    ch for ch in value
    if unicodedata.category(ch) not in ("So", "Sk", "Cf")
    and ord(ch) not in (0xFE0E, 0xFE0F)
  )
  value = re.sub(r"\s+", " ", value)
  return value.strip(" -–—|·,;:#")

def split_artist_title(title, uploader=""):
  clean = _clean_lyrics_text(title)
  artist = _clean_lyrics_text(uploader)
  artist = re.sub(r"(?i)\s*[-–—|]?\s*topic$", "", artist).strip()
  if artist.casefold() in {"unknown", "unknown artist", "неизвестен", "неизвестный автор", "various artists"}:
    artist = ""
  name = clean
  # Common platform title layouts; uploader remains authoritative when available.
  parts = re.split(r"\s+[-–—|·]\s+", clean, maxsplit=1)
  if len(parts) == 2:
    left, right = (_clean_lyrics_text(part) for part in parts)
    if artist:
      # Prefer the side that does not repeat the uploader as the song title.
      if _text_match_ratio(artist, left) >= 0.65:
        name = right
      elif _text_match_ratio(artist, right) >= 0.65:
        name = left
      else:
        artist, name = left, right
    else:
      artist, name = left, right
  else:
    by_match = re.match(r"(?is)^(.+?)\s+by\s+(.+)$", clean)
    if by_match:
      name, parsed_artist = _clean_lyrics_text(by_match.group(1)), _clean_lyrics_text(by_match.group(2))
      if not artist:
        artist = parsed_artist
  return artist, name
def fetch_lyrics_lyricscom(title, uploader=""):
  artist, name = split_artist_title(title, uploader)
  if not name:
    return None
  query = f"{artist} {name}".strip()
  search_url = "https://www.lyrics.com/serp.php?" + urlencode({"st": query})
  try:
    page = _fetch_lyricscom_html(search_url, timeout=8, max_bytes=2 * 1024 * 1024)
  except Exception as e:
    print(f"Поиск текста песни в Lyrics.com недоступен: {e!r}")
    return None
  pattern = re.compile(
    r"<a\b[^>]*href=[\"'](?P<href>[^\"']*/lyric/\d+[^\"']*)[\"'][^>]*>(?P<title>.*?)</a>",
    re.I | re.S
  )
  name_tokens = set(norm_text(name).split())
  candidates = []
  seen = set()
  artist_tokens = set(norm_text(artist).split())
  for match in pattern.finditer(page):
    href = unescape(match.group("href"))
    url = urljoin("https://www.lyrics.com", href)
    candidate_title = re.sub(r"<[^>]+>", " ", match.group("title"))
    candidate_title = re.sub(r"\s+", " ", unescape(candidate_title)).strip()
    if not url or url in seen or not candidate_title:
      continue
    seen.add(url)
    title_tokens = set(norm_text(candidate_title).split())
    overlap = len(name_tokens & title_tokens) / max(1, len(name_tokens))
    context = page[max(0, match.start() - 500):min(len(page), match.end() + 500)]
    context = set(norm_text(re.sub(r"<[^>]+>", " ", unescape(context))).split())
    artist_overlap = len(artist_tokens & context) / max(1, len(artist_tokens)) if artist_tokens else 1
    if (overlap >= 0.5 or norm_text(name) in norm_text(candidate_title)) and artist_overlap >= 0.5:
      candidates.append((overlap + artist_overlap, url))
    if len(candidates) >= 4:
      break
  candidates.sort(reverse=True)
  for _, url in candidates:
    try:
      song_page = _fetch_lyricscom_html(url, timeout=7, max_bytes=1024 * 1024)
      block = re.search(
        r"<(?:pre|div)\b[^>]*id=[\"']lyric-body-text[\"'][^>]*>(.*?)</(?:pre|div)>",
        song_page,
        re.I | re.S
      )
      if not block:
        continue
      text = re.sub(r"<br\s*/?>", "\n", block.group(1), flags=re.I)
      text = re.sub(r"</p\s*>", "\n", text, flags=re.I)
      text = re.sub(r"<[^>]+>", "", text)
      text = unescape(text)
      text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
      if len(text) >= 40:
        return text[:12000]
    except Exception as e:
      print(f"Не удалось получить текст с Lyrics.com: {e!r}")
  return None

def _genius_slugify(value):
  _translit = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
  }
  text = _clean_lyrics_text(value).casefold().replace("&", " and ")
  text = "".join(_translit.get(ch, ch) for ch in text)
  text = re.sub(r"[^a-z0-9]+", "-", text)
  return text.strip("-")[:80].strip("-")

def _fetch_genius_html(url, timeout=8, max_bytes=2 * 1024 * 1024):
  request = urllib.request.Request(
    url,
    headers={
      "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
      "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
      "Referer": "https://genius.com/",
      "Upgrade-Insecure-Requests": "1",
      "sec-fetch-dest": "document",
      "sec-fetch-mode": "navigate",
      "sec-fetch-site": "same-origin",
    },
  )
  try:
    with urllib.request.urlopen(request, timeout=timeout) as response:
      raw = response.read(max_bytes + 1)
      if len(raw) > max_bytes:
        print(f"[LYRICS-HTTP] genius.com страница слишком большая url={url[:120]}")
        return None
      charset = response.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")
  except urllib.error.HTTPError as e:
    # С серверных IP Genius нередко отвечает 403 (Cloudflare) — это должно
    # быть видно в Render-логе, иначе fallback выглядит как «текста нет».
    print(f"[LYRICS-HTTP] genius.com HTTP {e.code} url={url[:120]}")
    return None
  except Exception as e:
    print(f"[LYRICS-HTTP] genius.com ошибка запроса: {e!r}")
    return None

def _parse_genius_lyrics_html(page):
  """Достаёт текст из div[data-lyrics-container] страницы Genius.

  Заголовки секций ([Verse], [Chorus], ...) отбрасываем: фронту нужны только
  поющиеся строки, иначе выравнивание по голосу будет «петь» заголовки.
  """
  if not page:
    return None
  from html.parser import HTMLParser
  class _GeniusContainerParser(HTMLParser):
    def __init__(self):
      super().__init__(convert_charrefs=True)
      self.containers = []
      self._buf = None
      self._depth = 0
    def handle_starttag(self, tag, attrs):
      if self._buf is None:
        if tag == "div" and dict(attrs).get("data-lyrics-container") == "true":
          self._buf = []
          self._depth = 1
        return
      if tag == "div":
        self._depth += 1
      elif tag == "br":
        self._buf.append("\n")
      elif tag in ("p", "h1", "h2", "h3"):
        self._buf.append("\n")
    def handle_endtag(self, tag):
      if self._buf is None:
        return
      if tag == "div":
        self._depth -= 1
        if self._depth == 0:
          self.containers.append("".join(self._buf))
          self._buf = None
      elif tag in ("p", "h1", "h2", "h3"):
        self._buf.append("\n")
    def handle_data(self, data):
      if self._buf is not None:
        self._buf.append(data)
  parser = _GeniusContainerParser()
  try:
    parser.feed(page)
  except Exception as e:
    print(f"[LYRICS] Genius: не удалось разобрать страницу: {e!r}")
    return None
  lines = []
  for container in parser.containers:
    for raw_line in container.splitlines():
      line = re.sub(r"\s+", " ", unescape(raw_line)).strip()
      if not line:
        continue
      if re.fullmatch(r"\[[^\]]{1,80}\]", line):
        continue
      if line.casefold() in {"lyrics", "текст песни"}:
        continue
      lines.append(line)
  text = "\n".join(lines).strip()
  if len(text) < 40:
    return None
  return text[:12000]

def fetch_lyrics_genius(title, uploader=""):
  """Plain-текст с Genius (без таймкодов).

  Тайминги для подсветки Genius не даёт: обычный текст потом выравнивает
  существующий whisper-путь в Mini App (POST /api/lyrics/align).
  Полный текст API Genius не отдаёт, поэтому: поиск по API (если задан
  GENIUS_ACCESS_TOKEN) даёт точный URL страницы, без токена пробуем
  угадать URL по слагу «исполнитель-название-lyrics».
  """
  artist, name = split_artist_title(title, uploader)
  if not name:
    return None
  urls = []
  token = os.environ.get("GENIUS_ACCESS_TOKEN", "").strip()
  if token:
    query = f"{artist} {name}".strip() or name
    request = urllib.request.Request(
      "https://api.genius.com/search?" + urlencode({"q": query}),
      headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "TelegramMusicBot/1.0",
      },
    )
    try:
      with urllib.request.urlopen(request, timeout=8) as response:
        data = json.loads(response.read(512 * 1024 + 1).decode("utf-8", errors="replace"))
      hits = (((data or {}).get("response") or {}).get("hits") or []) if isinstance(data, dict) else []
      expected_norm = norm_text(name)
      blocked_words = {"translation", "translated", "перевод", "live", "remix",
                       "karaoke", "instrumental", "acoustic", "sped", "slowed"}
      scored = []
      for hit in hits:
        result = (hit or {}).get("result") or {}
        cand_title = str(result.get("title") or "")
        cand_artist = str((result.get("primary_artist") or {}).get("name") or "")
        cand_url = str(result.get("url") or "")
        if not cand_url.startswith("https://genius.com/") or not cand_title:
          continue
        combined_norm = norm_text(cand_title + " " + str(result.get("full_title") or "") + " " + cand_url)
        cand_tokens = set(combined_norm.split())
        # Переводы/live/remix-ы не нужны, если в исходном названии их нет.
        if any(word in cand_tokens and word not in expected_norm.split() for word in blocked_words):
          continue
        if "sped up" in combined_norm and "sped up" not in expected_norm:
          continue
        title_score = _text_match_ratio(name, cand_title)
        artist_score = _text_match_ratio(artist, cand_artist) if artist else 0.7
        if title_score < 0.55 and artist_score < 0.55:
          continue
        if artist and artist_score < 0.40 and title_score < 0.85:
          continue
        scored.append((title_score * 0.7 + artist_score * 0.3, cand_url))
      scored.sort(reverse=True)
      urls.extend(url for _score, url in scored[:1])
    except urllib.error.HTTPError as e:
      print(f"[LYRICS-HTTP] api.genius.com HTTP {e.code}")
    except Exception as e:
      print(f"[LYRICS] Genius API недоступен: {e!r}")
  artist_slug = _genius_slugify(artist)
  title_slug = _genius_slugify(name)
  if title_slug:
    slug = f"{artist_slug}-{title_slug}-lyrics" if artist_slug else f"{title_slug}-lyrics"
    urls.append("https://genius.com/" + slug)
  urls = list(dict.fromkeys(urls))
  for url in urls[:2]:
    page = _fetch_genius_html(url, timeout=8)
    if not page:
      continue
    text = _parse_genius_lyrics_html(page)
    if text:
      print(f"[LYRICS] Genius: {artist} - {name} | url={url[:120]}")
      return text
    print(f"[LYRICS] Genius: страница открылась, но текст не найден url={url[:120]}")
  return None

def _azlyrics_slug(value):
  # AZLyrics-слаг: транслит + только буквы/цифры без разделителей
  # ("Blinding Lights" -> blindinglights, "Рапапам" -> rapapam).
  return re.sub(r"[^a-z0-9]", "", _genius_slugify(value))

def _azlyrics_artist_slugs(artist):
  cleaned = _clean_lyrics_text(artist)
  candidates = []
  def add(value):
    slug = _azlyrics_slug(value)
    variants = []
    if slug.startswith("the") and len(slug) > 3:
      variants.append(slug[3:])  # AZLyrics отбрасывает «The» у артиста
    variants.append(slug)
    for variant in variants:
      if variant and variant not in candidates:
        candidates.append(variant)
  if cleaned:
    add(cleaned)
    # Основной исполнитель из коллаборации: «Miyagi & Andy Panda» -> miyagi.
    first = re.split(r"\s*(?:&|,|\+)\s*", cleaned, maxsplit=1)[0]
    if first:
      add(first)
    words = cleaned.split()
    if words:
      add(words[0])
  return candidates[:3]

def _fetch_azlyrics_html(url, timeout=6, max_bytes=2 * 1024 * 1024):
  request = urllib.request.Request(
    url,
    headers={
      "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml",
      "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
      "Referer": "https://www.azlyrics.com/",
    },
  )
  try:
    with urllib.request.urlopen(request, timeout=timeout) as response:
      raw = response.read(max_bytes + 1)
      if len(raw) > max_bytes:
        print(f"[LYRICS-HTTP] azlyrics.com страница слишком большая url={url[:120]}")
        return None
      charset = response.headers.get_content_charset() or "utf-8"
      final_url = response.geturl() or ""
    page = raw.decode(charset, errors="replace")
    if "b.azlyrics.com" in final_url or "unusual activity" in page.lower():
      print(f"[LYRICS-HTTP] azlyrics.com проверка бота (challenge) url={url[:120]}")
      return None
    return page
  except urllib.error.HTTPError as e:
    # 404 на угаданном слаге — обычное дело, не шумим; остальное видно в логе.
    if e.code != 404:
      print(f"[LYRICS-HTTP] azlyrics.com HTTP {e.code} url={url[:120]}")
    return None
  except Exception as e:
    print(f"[LYRICS-HTTP] azlyrics.com ошибка запроса: {e!r}")
    return None

def _parse_azlyrics_html(page):
  """Текст песни на странице AZLyrics: блок после div.ringtone."""
  if not page or "unusual activity" in page.lower():
    return None
  ringtone = re.search(r'<div class="ringtone">.*?</div>', page, flags=re.S | re.I)
  start = ringtone.end() if ringtone else 0
  div_match = re.search(r"<div[^>]*>", page[start:], flags=re.I)
  if not div_match:
    return None
  content_start = start + div_match.end()
  content_end = page.find("</div>", content_start)
  if content_end < 0:
    return None
  block = page[content_start:content_end]
  block = re.sub(r"<!--.*?-->", "", block, flags=re.S)
  block = re.sub(r"<br\s*/?>", "\n", block, flags=re.I)
  block = re.sub(r"</?(?:p|div|h\d)[^>]*>", "\n", block, flags=re.I)
  block = re.sub(r"<[^>]+>", "", block)
  lines = []
  for raw_line in unescape(block).splitlines():
    line = re.sub(r"\s+", " ", raw_line).strip()
    if line:
      lines.append(line)
  text = "\n".join(lines).strip()
  if len(text) < 40:
    return None
  return text[:12000]

def _azlyrics_page_matches(page, expected_title):
  """Проверяем по <title>, что страница именно этой песни (слаги могут совпасть случайно)."""
  match = re.search(r"<title>(.*?)</title>", page or "", flags=re.S | re.I)
  if not match:
    return False
  title_text = unescape(re.sub(r"<[^>]+>", " ", match.group(1))).strip()
  title_text = re.sub(r"\s*(?:\||-)\s*(?:Lyrics at AZLyrics\.com|AZLyrics\.com)\s*$", "", title_text, flags=re.I)
  core = title_text.split(" - ", 1)[1] if " - " in title_text else title_text
  core = re.sub(r"(?i)^текст песни\s*", "", core).strip()
  core = re.sub(r"(?i)\s*lyrics\s*$", "", core).strip().strip("\"«»")
  return (_text_match_ratio(expected_title, core) >= 0.75
          or _text_match_ratio(expected_title, title_text) >= 0.75)

def fetch_lyrics_azlyrics(title, uploader=""):
  """Plain-текст с AZLyrics (без таймкодов; тайминги даст whisper-выравнивание).

  Сначала угадываем прямой слаг песни, если не угадали (частый случай для
  русских названий — там числовой ID вроде 1883839.html) — берём страницу
  артиста и выбираем песню по названию ссылки.
  """
  artist, name = split_artist_title(title, uploader)
  if not name:
    return None
  song_slug = _azlyrics_slug(name)
  artist_slugs = _azlyrics_artist_slugs(artist)
  attempted = []
  def try_url(url):
    if url in attempted:
      return None
    attempted.append(url)
    page = _fetch_azlyrics_html(url, timeout=6)
    if not page:
      return None
    if not _azlyrics_page_matches(page, name):
      print(f"[LYRICS] AZLyrics: страница не той песни url={url[:120]}")
      return None
    text = _parse_azlyrics_html(page)
    if text:
      print(f"[LYRICS] AZLyrics: {artist} - {name} | url={url[:120]}")
      return text
    print(f"[LYRICS] AZLyrics: страница открылась, но текст не найден url={url[:120]}")
    return None
  for slug in artist_slugs[:2]:
    if slug and song_slug:
      text = try_url(f"https://www.azlyrics.com/lyrics/{slug}/{song_slug}.html")
      if text:
        return text
  for slug in artist_slugs[:2]:
    if not slug:
      continue
    page = _fetch_azlyrics_html(f"https://www.azlyrics.com/{slug[0]}/{slug}.html", timeout=6)
    if not page:
      continue
    best = None
    link_re = re.compile(r'<a\b[^>]*href=["\'](/lyrics/[^"\']+\.html)["\'][^>]*>(.*?)</a>', flags=re.S | re.I)
    for link_match in link_re.finditer(page):
      href = link_match.group(1)
      if not href.startswith(f"/lyrics/{slug}/"):
        continue
      link_text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", link_match.group(2)))).strip().strip("\"«»")
      if not link_text:
        continue
      score = _text_match_ratio(name, link_text)
      if best is None or score > best[0]:
        best = (score, href)
    if best and best[0] >= 0.85:
      text = try_url("https://www.azlyrics.com" + best[1])
      if text:
        return text
  return None

def _fetch_plain_lyrics_parallel(title, artist=""):
  """Plain-источники параллельно: lyrics.ovh, AZLyrics и Genius.

  Источники друг другу не мешают: каждый только возвращает текст или None,
  общий результат выбирает арбитр по приоритету azlyrics > genius > lyrics.ovh.
  Ждём максимум 10 секунд и берём то, что успело прийти.
  Возвращает (plain, source).
  """
  def via_lyrics_ovh():
    ovh_artist, ovh_title = split_artist_title(title, artist)
    if not ovh_artist or not ovh_title:
      return None
    data = _http_json(
      "https://api.lyrics.ovh/v1/" + quote(ovh_artist, safe="") + "/" + quote(ovh_title, safe=""),
      timeout=6,
    )
    if isinstance(data, dict) and data.get("lyrics"):
      return str(data["lyrics"]).strip()[:12000] or None
    return None
  jobs = (
    ("azlyrics", lambda: fetch_lyrics_azlyrics(title, artist)),
    ("genius", lambda: fetch_lyrics_genius(title, artist)),
    ("lyrics.ovh", via_lyrics_ovh),
  )
  pool = ThreadPoolExecutor(max_workers=3)
  futures = {pool.submit(job): source for source, job in jobs}
  results = {}
  try:
    for future in as_completed(futures, timeout=10):
      source = futures[future]
      try:
        text = future.result()
      except Exception as e:
        print(f"[LYRICS] {source} упал с ошибкой: {e!r}")
        continue
      if text:
        results[source] = str(text)[:12000]
  except Exception as e:
    print(f"[LYRICS] параллельный поиск plain-текстов: {e!r} (беру что успело прийти)")
  finally:
    pool.shutdown(wait=False)
  for source in ("azlyrics", "genius", "lyrics.ovh"):
    if results.get(source):
      return results[source], source
  return None, "lyrics"

def _text_match_ratio(target, candidate):
  from difflib import SequenceMatcher
  target_norm = norm_text(target)
  candidate_norm = norm_text(candidate)
  if not target_norm or not candidate_norm:
    return 0.0
  if target_norm == candidate_norm:
    return 1.0
  if target_norm in candidate_norm:
    return 0.95
  target_tokens = set(target_norm.split())
  candidate_tokens = set(candidate_norm.split())
  overlap = len(target_tokens & candidate_tokens) / max(1, len(target_tokens))
  best = max(overlap, SequenceMatcher(None, target_norm, candidate_norm).ratio())
  # Русские названия часто лежат в LRCLIB латиницей (транслит) и наоборот:
  # «Рапапам» != «Rapapam» посимвольно, но после транслитерации совпадают.
  if re.search(r"[а-яё]", target_norm + " " + candidate_norm):
    _translit = {
      "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
      "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
      "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
      "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
      "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    }
    def _to_latin(value):
      return "".join(_translit.get(ch, ch) for ch in value)
    target_lat = _to_latin(target_norm)
    candidate_lat = _to_latin(candidate_norm)
    if target_lat == candidate_lat:
      return 1.0
    if target_lat and target_lat in candidate_lat:
      best = max(best, 0.95)
    lat_overlap = len(set(target_lat.split()) & set(candidate_lat.split())) / max(1, len(target_lat.split()))
    best = max(best, lat_overlap, SequenceMatcher(None, target_lat, candidate_lat).ratio())
  return best

LRC_STAMP_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.,](\d{1,3}))?\]")
LRC_OFFSET_RE = re.compile(r"\[offset:\s*([+-]?\d+)\]", re.I)

def _lrc_seconds(minutes, seconds, fraction=""):
  fraction = re.sub(r"\D", "", fraction or "")[:3].ljust(3, "0")
  return int(minutes) * 60 + int(seconds) + int(fraction) / 1000.0

def parse_lrc_timestamps(lrc_text):
  """Разбирает LRC в список (time, text) с учётом тегов [offset:] и мульти-меток."""
  if not lrc_text:
    return []
  offset_match = LRC_OFFSET_RE.search(lrc_text)
  offset = int(offset_match.group(1)) / 1000.0 if offset_match else 0.0
  lines = []
  for raw in str(lrc_text).replace("\r", "").split("\n"):
    stamps = list(LRC_STAMP_RE.finditer(raw))
    if not stamps:
      continue
    text = LRC_STAMP_RE.sub("", raw).strip()
    if not text:
      continue
    for stamp in stamps:
      stamp_time = _lrc_seconds(stamp.group(1), stamp.group(2), stamp.group(3)) - offset
      lines.append((max(0.0, stamp_time), text))
  lines.sort(key=lambda item: item[0])
  deduped = []
  for stamp_time, text in lines:
    if deduped and abs(deduped[-1][0] - stamp_time) < 0.001 and deduped[-1][1] == text:
      continue
    deduped.append((stamp_time, text))
  return deduped

def _lrc_to_plain_text(lrc_text):
  lines = []
  for raw in str(lrc_text or "").replace("\r", "").split("\n"):
    raw = raw.strip()
    if not raw or re.match(r"^\[(?:ar|al|ti|au|by|re|ve|length|offset):", raw, re.I):
      continue
    text = LRC_STAMP_RE.sub("", raw).strip()
    if text:
      lines.append(text)
  return "\n".join(lines).strip()

def _duration_close(candidate_duration, target_duration, tolerance=None):
  try:
    candidate = float(candidate_duration)
    target = float(target_duration)
  except (TypeError, ValueError):
    return False
  if candidate <= 0 or target <= 0:
    return False
  # LRCLIB versions are accepted only when duration agrees closely with source audio.
  limit = 3.0 if tolerance is None else float(tolerance)
  return abs(candidate - target) <= limit

def _duration_compatible_for_variant(item, target_duration, title, artist=""):
  """Allow a canonical lyric record for a speed-shifted copy, but only on a strong title/artist match."""
  if not isinstance(item, dict):
    return False
  if _duration_close(item.get("duration"), target_duration, 3.0):
    return True
  try:
    candidate_duration = float(item.get("duration"))
    target = float(target_duration)
  except (TypeError, ValueError):
    return False
  if candidate_duration <= 0 or target <= 0:
    return False
  ratio = candidate_duration / target
  if not 0.55 <= ratio <= 1.8:
    return False
  expected_artist, expected_title = split_artist_title(title, artist)
  title_score = _text_match_ratio(expected_title, str(item.get("trackName") or ""))
  artist_score = _text_match_ratio(expected_artist, str(item.get("artistName") or "")) if expected_artist else 1.0
  # Почти точное название перевешивает uploader-каналь перезаливки.
  return title_score >= 0.88 and (artist_score >= 0.72 or title_score >= 0.95)

def _lrclib_content_score(item):
  synced = str(item.get("syncedLyrics") or "").strip()
  if synced:
    line_count = len(parse_lrc_timestamps(synced))
    return min(1.0, line_count / 12.0) if line_count else 0.0
  plain = str(item.get("plainLyrics") or "").strip()
  return min(0.6, len(plain) / 400.0 * 0.6) if plain else 0.0

def _lrclib_candidate_score(item, name, artist, target_duration):
  title_score = _text_match_ratio(name, str(item.get("trackName") or ""))
  artist_score = _text_match_ratio(artist, str(item.get("artistName") or "")) if artist else 0.7
  # Uploader с SoundCloud нередко — канал перезаливки, а не настоящий автор:
  # если название совпало сильно, чужой «исполнитель» не должен отбрасывать
  # кандидата, которого сервер LRCLIB уже нашёл по поисковому запросу.
  if title_score < 0.55 and artist_score < 0.55:
    return None
  if artist and artist_score < 0.40 and title_score < 0.85:
    return None
  item_duration = item.get("duration")
  if target_duration > 0:
    try:
      difference = abs(float(item_duration) - target_duration)
      duration_score = max(0.0, 1.0 - difference / max(3.0, target_duration * 0.15))
    except (TypeError, ValueError):
      duration_score = 0.0
  else:
    duration_score = 0.5
  return (duration_score * 0.48 + title_score * 0.30 + artist_score * 0.12 +
          (0.07 if item.get("syncedLyrics") else 0.0) + _lrclib_content_score(item) * 0.03)

def _lrclib_query_variants(title, artist):
  variants = []
  def add(value):
    value = re.sub(r"\s+", " ", _clean_lyrics_text(value)).strip()
    if value and value.casefold() not in {v.casefold() for v in variants}:
      variants.append(value)
  if artist:
    add(f"{artist} {title}")
    add(title)
  else:
    # With no reliable uploader, query both common title layouts.
    parts = re.split(r"\s+[-–—|·]\s+", title, maxsplit=1)
    if len(parts) == 2:
      add(f"{parts[0]} {parts[1]}")
      add(f"{parts[1]} {parts[0]}")
    add(title)
  return variants[:4]

def _lrclib_find_candidates(title, artist="", duration=None):
  raw_title = _clean_lyrics_text(title)
  artist, name = _clean_lyrics_text(artist), raw_title
  explicit_artist = bool(artist)
  match_pairs = []
  if not artist:
    inferred_artist, inferred_title = split_artist_title(raw_title, "")
    if inferred_artist and inferred_title:
      artist, name = inferred_artist, inferred_title
      # No trusted uploader: compare both plausible Artist - Title orientations.
      match_pairs = [(name, artist), (artist, name)]
  if not match_pairs:
    match_pairs = [(name, artist)]
  if explicit_artist:
    # Название вида «Исполнитель - Песня» разбираем дополнительно: uploader
    # мог оказаться каналом перезаливки, и тогда настоящее имя — в названии.
    _inf_artist, _inf_title = split_artist_title(raw_title, "")
    if _inf_title and _inf_title.casefold() != name.casefold():
      match_pairs.append((_inf_title, _inf_artist))
      match_pairs.append((_inf_title, ""))
  try:
    target_duration = float(duration) if duration is not None else 0.0
  except (TypeError, ValueError):
    target_duration = 0.0
  if not name:
    return [], target_duration
  items = []
  if explicit_artist:
    params = {"artist_name": artist, "track_name": name}
    if target_duration > 0:
      params["duration"] = round(target_duration)
    direct = _http_json("https://lrclib.net/api/get?" + urlencode(params), timeout=8)
    if isinstance(direct, dict):
      items.append(direct)
  query_variants = _lrclib_query_variants(name, artist)
  if not _clean_lyrics_text((title or "")) == name:
    query_variants.extend(_lrclib_query_variants(raw_title, ""))
  if artist and raw_title != name:
    query_variants.extend([f"{name} {artist}", f"{artist} {name}"])
  _ia, _it = split_artist_title(raw_title, "")
  if _it and _it.casefold() != name.casefold():
    if _ia:
      query_variants.append(f"{_ia} {_it}")
    query_variants.append(_it)
  query_variants = list(dict.fromkeys(q for q in query_variants if q))[:6]
  for query in query_variants:
    result = _http_json("https://lrclib.net/api/search?" + urlencode({"q": query}), timeout=8)
    if isinstance(result, list):
      items.extend(item for item in result if isinstance(item, dict))
  unique = []
  seen = set()
  for item in items:
    key = item.get("id") or (item.get("artistName"), item.get("trackName"), item.get("duration"))
    if key not in seen:
      seen.add(key)
      unique.append(item)
  scored = []
  for item in unique:
    pair_scores = [_lrclib_candidate_score(item, pair_name, pair_artist, target_duration)
                   for pair_name, pair_artist in match_pairs]
    valid_scores = [score for score in pair_scores if score is not None]
    score = max(valid_scores) if valid_scores else None
    if score is None or not (item.get("plainLyrics") or item.get("syncedLyrics")):
      continue
    try:
      duration_delta = abs(float(item.get("duration")) - target_duration) if target_duration > 0 else 0.0
    except (TypeError, ValueError):
      duration_delta = float("inf")
    # Длительность решает только грубо (бакеты 3/10 сек): внутри бакета важнее
    # совпадение названия/исполнителя и качество текста — иначе выбиралась
    # «чужая» версия с чуть более близкой длительностью, но другим вступлением.
    bucket = 0 if duration_delta <= 3 else 1 if duration_delta <= 10 else 2
    scored.append((bucket, duration_delta, -score, item))
  if unique and not scored:
    # LRCLIB что-то нашёл, но наш фильтр всё отрезал — это видно теперь в логе,
    # иначе казалось, что «текста в базе точно нет».
    print(f"[LYRICS] LRCLIB вернул {len(unique)} вариант(ов), все отсеяны фильтром: artist={artist!r} name={name!r} dur={target_duration}")
  scored.sort(key=lambda entry: (entry[0], entry[2], entry[1]))
  return [item for _, _, _, item in scored], target_duration

def _lrclib_item_by_id(record_id):
  value = str(record_id or "").strip()
  if not re.fullmatch(r"\d{1,12}", value):
    return None
  item = _http_json("https://lrclib.net/api/get/" + quote(value, safe=""), timeout=8)
  return item if isinstance(item, dict) else None

def _lrclib_search_detailed(title, artist, duration=None):
  candidates, target_duration = _lrclib_find_candidates(title, artist, duration)
  if target_duration > 0:
    candidates = [item for item in candidates
                  if _duration_compatible_for_variant(item, target_duration, title, artist)]
  if not candidates:
    return None, None, None
  chosen = candidates[0]
  plain = str(chosen.get("plainLyrics") or "").strip()
  synced = str(chosen.get("syncedLyrics") or "").strip()
  if not plain and synced:
    plain = _lrc_to_plain_text(synced)
  try:
    chosen_duration = float(chosen.get("duration")) if chosen.get("duration") else None
  except (TypeError, ValueError):
    chosen_duration = None
  return (plain[:12000] or None), (synced[:12000] or None), chosen_duration

def _lrclib_entry(title, uploader="", duration=None):
  artist, name = split_artist_title(title, uploader)
  plain, synced, real_duration = _lrclib_search_detailed(name, artist, duration)
  if not plain and not synced:
    return None
  return {"plainLyrics": plain or "", "syncedLyrics": synced or "",
          "duration": real_duration,
          "_duration_mismatch": bool(synced and duration and real_duration and not _duration_close(real_duration, duration))}

def fetch_lyrics_detailed(title, uploader="", duration=None):
  """Возвращает (plain, synced, реальная длительность источника)."""
  artist, name = split_artist_title(title, uploader)
  plain, synced, real_duration = _lrclib_search_detailed(name, artist, duration)
  if not plain and not synced:
    plain, _plain_source = _fetch_plain_lyrics_parallel(title, uploader)
    plain = plain or None
  if not plain and not synced:
    plain = fetch_lyrics_lyricscom(title, uploader) or None
  return plain, synced, real_duration

def fetch_lyrics_bundle(title, uploader="", duration=None):
  plain, synced, _real_duration = fetch_lyrics_detailed(title, uploader, duration)
  return (plain or "")[:12000], synced[:12000] if synced else None

def fetch_lyrics(title, uploader="", duration=None):
  """Предпочитает LRCLIB LRC; plain-текст используется только как fallback."""
  plain, synced = fetch_lyrics_bundle(title, uploader, duration)
  return (synced or plain or None)

def fetch_synced_lyrics(title, uploader="", duration=None):
  return fetch_lyrics_bundle(title, uploader, duration)[1]

def restore_all_data():
  global active_users, stats_data, audio_cache, user_settings, backup_msg_id, users_offset
  try:
    chat = bot.get_chat(BACKUP_CHANNEL_ID)
    if chat.pinned_message and chat.pinned_message.document:
      backup_msg_id = chat.pinned_message.message_id
      file_info = bot.get_file(chat.pinned_message.document.file_id)
      downloaded_file = bot.download_file(file_info.file_path)
      data = json.loads(downloaded_file.decode('utf-8'))
      raw_users = data.get("users", {})
      now = time.time()
      month_ago = now - (28 * 24 * 60 * 60)
      if isinstance(raw_users, list):
        active_users = {}
        for uid in raw_users:
          active_users[str(uid)] = now
      elif isinstance(raw_users, dict):
        active_users = {str(uid): t for uid, t in raw_users.items() if t >= month_ago}
      else:
        active_users = {}
      loaded_stats = data.get("stats", {})
      stats_data = loaded_stats if isinstance(loaded_stats, dict) else {}
      stats_data.setdefault("total_downloads", 0)
      audio_cache = data.get("cache", {}) or {}
      user_settings = data.get("settings", {}) or {}
      users_offset = data.get("users_offset", 0)
      active_users[str(ADMIN_ID)] = now
      print("✅ Все данные успешно восстановлены!")
  except Exception as e:
    print(f"⚠️ Ошибка или отсутствие закрепа при автовосстановлении: {e}")
    active_users[str(ADMIN_ID)] = time.time()
def _serialize_state():
  for _ in range(5):
    try:
      active_users[str(ADMIN_ID)] = time.time()
      return json.dumps({
        "users": active_users,
        "stats": stats_data,
        "cache": audio_cache,
        "settings": user_settings,
        "users_offset": users_offset
      }, ensure_ascii=False)
    except RuntimeError:
      time.sleep(0.05)
  return None
def save_all_data():
  global backup_msg_id
  with data_lock:
    try:
      payload = _serialize_state()
      if payload is None:
        print("Не удалось сериализовать данные для бэкапа")
        return
      with open("data.json", "w", encoding="utf-8") as f:
        f.write(payload)
      with open("data.json", "rb") as f:
        if backup_msg_id:
          try:
            bot.edit_message_media(
              chat_id=BACKUP_CHANNEL_ID,
              message_id=backup_msg_id,
              media=telebot.types.InputMediaDocument(f, caption="💾 Бэкап базы данных")
            )
            return
          except Exception as e:
            print(f"Не удалось обновить бэкап: {e}")
            f.seek(0)
        msg = bot.send_document(BACKUP_CHANNEL_ID, f, caption="💾 Бэкап базы данных")
        backup_msg_id = msg.message_id
        try:
          bot.unpin_all_chat_messages(BACKUP_CHANNEL_ID)
          bot.pin_chat_message(BACKUP_CHANNEL_ID, backup_msg_id, disable_notification=True)
        except Exception as pe:
          print(f"Ошибка закрепления: {pe}")
    except Exception as e:
      print(f"Ошибка сохранения бэкапа: {e}")
SAVE_DELAY = 20
_save_dirty = threading.Event()
def request_save():
  _save_dirty.set()
def _saver_loop():
  while True:
    _save_dirty.wait()
    time.sleep(SAVE_DELAY)
    _save_dirty.clear()
    save_all_data()
restore_all_data()
bot_start_time = time.time()
threading.Thread(target=_saver_loop, daemon=True).start()
threading.Thread(target=vip_reminder_loop, daemon=True).start()
def register_user(chat_id):
  key = str(chat_id)
  now = time.time()
  prev = active_users.get(key)
  active_users[key] = now
  if prev is None or now - prev > 600:
    request_save()
def open_app_markup():
  markup = InlineKeyboardMarkup()
  markup.add(InlineKeyboardButton(
    text="🎧 Открыть музыкальное приложение",
    web_app=telebot.types.WebAppInfo(url=WEB_APP_URL)
  ))
  return markup
def _resolve_telegram_username(username):
  name = str(username or "").strip().lstrip("@")
  if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", name):
    return None
  try:
    chat = bot.get_chat("@" + name)
    chat_id = int(getattr(chat, "id", 0) or 0)
    return chat_id if chat_id > 0 else None
  except Exception as e:
    print(f"Не удалось разрешить username @{name}: {e!r}")
    return None
def _validate_gift_recipient(payer_id, recipient_id):
  try:
    recipient_id = int(recipient_id)
  except (TypeError, ValueError):
    return None, "❌ Не понял, кому дарить. Укажи числовой Telegram ID друга или его @username."
  if recipient_id <= 0:
    return None, "❌ Некорректный ID пользователя."
  if recipient_id == int(payer_id):
    return None, "❌ Нельзя подарить VIP самому себе — выбери другого пользователя."
  return recipient_id, None
def _send_gift_invoice(chat_id, payer_id, recipient_id, days):
  plan = VIP_PLANS.get(days)
  if not plan:
    return False
  payload = f"gift_{days}_{recipient_id}_{int(payer_id)}"
  send_invoice_stars(
    chat_id,
    plan["stars"],
    f"🎁 Подарок: {plan['title']}",
    payload,
    description=f"VIP в подарок на {days} дн. для пользователя {recipient_id}",
  )
  return True
def send_gift_vip_menu(chat_id, user_id):
  markup = InlineKeyboardMarkup(row_width=1)
  markup.add(
    InlineKeyboardButton("🎁 Подарить VIP на 1 неделю — 50 ⭐", callback_data="giftplan_7"),
    InlineKeyboardButton("🎁 Подарить VIP на 1 месяц — 150 ⭐", callback_data="giftplan_30"),
  )
  bot.send_message(
    chat_id,
    "🎁 **Подарочный VIP**\n\n"
    "Выбери срок подарка, затем отправь мне Telegram ID друга числом, его `@username`, "
    "перешли сюда его сообщение или ответь на его сообщение.\n\n"
    "Быстрый вариант одной командой:\n"
    "`/giftvip @username 30` или `/giftvip 123456789 7`",
    parse_mode="Markdown",
    reply_markup=markup,
  )
def send_vip_menu(chat_id, user_id):
  markup = InlineKeyboardMarkup(row_width=1)
  markup.add(
    InlineKeyboardButton("👑 VIP на 1 неделю — 50 ⭐", callback_data="buy_vip_7"),
    InlineKeyboardButton("👑 VIP на 1 месяц — 150 ⭐ (выгода 25%)", callback_data="buy_vip_30"),
    InlineKeyboardButton("🎁 Подарить VIP другу", callback_data="gift_vip"),
  )
  text = (
    f"👑 **VIP подписка**\n\n{format_vip_status(user_id)}\n\n"
    "**Что даёт VIP:**\n"
    "🚀 Без обязательной подписки на группу\n"
    "📈 Выдача до 50 треков (вместо 25)\n"
    "📜 Тексты песен (`/lyrics название` и в приложении)\n"
    "🎚 Bass Boost, 8D, Slowed & Nightcore при скачивании\n"
    "🎨 Эксклюзивные темы приложения\n"
    "🎁 Подарочный VIP для друзей за Telegram Stars\n\n"
    "Покупка продлевает уже активную подписку."
  )
  bot.send_message(chat_id, text, parse_mode="Markdown", reply_markup=markup)
@bot.message_handler(commands=['start'])
def send_welcome(message):
  chat_id = message.chat.id
  register_user(chat_id)
  args = message.text.split(maxsplit=1)
  if len(args) > 1 and args[1].strip().lower() == "vip":
    send_vip_menu(chat_id, message.from_user.id)
    return
  text = (
    "👋 Напиши название песни, несколько слов из неё или отправь ссылку на видео или трек "
    "(TikTok, YouTube, Spotify, Apple Music, SoundCloud и др.) — я попробую найти трек. 🎵\n\n"
    f"💬 Наша группа: {INVITE_URL}\n\n"
    "👑 VIP подписка: /vip\n"
    "💖 Поддержка разработчика: /donate"
  )
  if message.chat.type == "private" and not WEB_APP_URL:
    text += "\n\n⚠️ Mini App пока не настроен. Проверь WEB_APP_URL в переменных Render."
  bot.send_message(chat_id, text, disable_web_page_preview=True)
  if message.chat.type == "private" and WEB_APP_URL:
    bot.send_message(chat_id, "Музыкальное приложение:", reply_markup=open_app_markup())
@bot.message_handler(commands=['vip'])
def vip_command(message):
  register_user(message.chat.id)
  send_vip_menu(message.chat.id, message.from_user.id)
@bot.callback_query_handler(func=lambda call: call.data == "show_vip")
def callback_show_vip(call):
  bot.answer_callback_query(call.id)
  send_vip_menu(call.message.chat.id, call.from_user.id)
@bot.callback_query_handler(func=lambda call: call.data == "gift_vip" or call.data.startswith("giftplan_"))
def handle_gift_vip_callback(call):
  chat_id = call.message.chat.id
  payer_id = call.from_user.id
  if call.data == "gift_vip":
    bot.answer_callback_query(call.id)
    send_gift_vip_menu(chat_id, payer_id)
    return
  try:
    days = int(call.data.replace("giftplan_", ""))
  except ValueError:
    return bot.answer_callback_query(call.id)
  if days not in VIP_PLANS:
    return bot.answer_callback_query(call.id, "Тариф не найден.")
  previous = waiting_for_gift_recipient.get(payer_id) or {}
  waiting_for_gift_recipient[payer_id] = {
    "days": days,
    "recipient_id": previous.get("recipient_id"),
  }
  bot.answer_callback_query(call.id, f"🎁 Подарок на {days} дн.")
  bot.send_message(
    chat_id,
    "🎁 Теперь отправь, кому дарим VIP:\n\n"
    "• числовой Telegram ID друга, например `123456789`\n"
    "• его `@username`\n"
    "• перешли сюда сообщение от него\n"
    "• или ответь на его сообщение\n\n"
    "Сразу после этого пришлю счёт на оплату за Telegram Stars.",
    parse_mode="Markdown",
  )
@bot.message_handler(commands=['giftvip', 'gift'])
def gift_vip_command(message):
  register_user(message.chat.id)
  payer_id = message.from_user.id
  chat_id = message.chat.id
  tokens = message.text.split()[1:]
  # Ответ на сообщение друга — получатель уже известен, нужен только срок (по умолчанию 30)
  reply_author = None
  if message.reply_to_message is not None and message.reply_to_message.from_user is not None:
    if not getattr(message.reply_to_message.from_user, "is_bot", False):
      reply_author = int(message.reply_to_message.from_user.id)
  days = None
  recipient_id = reply_author
  if tokens:
    first = tokens[0]
    if first.isdigit() and int(first) in VIP_PLANS and recipient_id is None and len(tokens) == 1:
      # /giftvip 30 — срок выбран, получателя спросим следующим сообщением
      days = int(first)
    elif first.startswith("@"):
      recipient_id = _resolve_telegram_username(first)
      if recipient_id is None:
        return bot.reply_to(message, "❌ Не нашёл такого пользователя. Проверь @username или укажи числовой ID.")
    elif first.isdigit():
      recipient_id = int(first)
    else:
      return bot.reply_to(message, "❗️ Пример: `/giftvip @username 30` или `/giftvip 123456789 7`", parse_mode="Markdown")
    if days is None and len(tokens) > 1:
      if tokens[1].isdigit() and int(tokens[1]) in VIP_PLANS:
        days = int(tokens[1])
      else:
        return bot.reply_to(message, "❗️ Срок должен быть 7 или 30 дней. Пример: `/giftvip @username 30`", parse_mode="Markdown")
  if recipient_id is None:
    waiting_for_gift_recipient[payer_id] = {"days": days, "recipient_id": None}
    if days is not None:
      bot.reply_to(
        message,
        "🎁 Теперь отправь, кому дарим VIP: числовой ID, `@username`, "
        "перешли его сообщение или ответь на него. Сразу пришлю счёт на оплату.",
      )
    else:
      send_gift_vip_menu(chat_id, payer_id)
    return
  if days is None:
    days = 30
  recipient_id, error = _validate_gift_recipient(payer_id, recipient_id)
  if error:
    return bot.reply_to(message, error)
  waiting_for_gift_recipient.pop(payer_id, None)
  _send_gift_invoice(chat_id, payer_id, recipient_id, days)
def _gift_recipient_from_message(message):
  """Достаёт получателя подарка из пересланного/ответного сообщения или текста."""
  forward_from = getattr(message, "forward_from", None)
  if forward_from is not None and getattr(forward_from, "id", None):
    return int(forward_from.id)
  reply = getattr(message, "reply_to_message", None)
  if reply is not None and getattr(reply, "from_user", None) is not None:
    if not getattr(reply.from_user, "is_bot", False):
      return int(reply.from_user.id)
  text = str(getattr(message, "text", "") or "").strip()
  if text.isdigit():
    return int(text)
  if text.startswith("@"):
    resolved = _resolve_telegram_username(text.split()[0])
    if resolved is not None:
      return resolved
  return None
@bot.message_handler(commands=['app', 'webapp', 'mini', 'player'])
def open_app_command(message):
  chat_id = message.chat.id
  register_user(chat_id)
  if not check_user_subscription(message.from_user.id):
    send_subscription_prompt(chat_id)
    return
  if not WEB_APP_URL:
    bot.send_message(chat_id, "⚠️ Mini App пока не настроен. Проверь WEB_APP_URL в переменных Render.")
    return
  bot.send_message(chat_id, "👇 Нажми на кнопку ниже, чтобы открыть приложение:", reply_markup=open_app_markup())
@bot.callback_query_handler(func=lambda call: call.data == "check_sub")
def callback_check_sub(call):
  chat_id = call.message.chat.id
  user_id = call.from_user.id
  if check_user_subscription(user_id):
    bot.answer_callback_query(call.id, "✅ Спасибо за подписку!", show_alert=True)
    try:
      bot.delete_message(chat_id, call.message.message_id)
    except Exception:
      pass
    register_user(chat_id)
    bot.send_message(
      chat_id,
      "🎉 Подписка подтверждена! Теперь вы можете пользоваться ботом. Просто напишите название трека 🎵"
    )
  else:
    bot.answer_callback_query(call.id, "❌ Вы еще не подписались на группу!", show_alert=True)
@bot.message_handler(commands=['setusers'])
def set_users_command(message):
  global users_offset
  if is_admin(message):
    args = message.text.split(maxsplit=1)
    if len(args) < 2 or not args[1].isdigit():
      bot.reply_to(message, "❗️ Укажи число. Пример: `/setusers 35`", parse_mode="Markdown")
      return
    target_count = int(args[1])
    now = time.time()
    month_ago = now - (28 * 24 * 60 * 60)
    current_real_count = sum(1 for uid, last_seen in list(active_users.items()) if last_seen >= month_ago)
    users_offset = target_count - current_real_count
    save_all_data()
    bot.reply_to(message, f"✅ Готово! Установлена поправка: `{users_offset}`. Теперь в статистике отображается нужное число.", parse_mode="Markdown")
  else:
    bot.reply_to(message, "❌ У вас нет прав для этой команды.")
def parse_admin_target(message):
  args = message.text.split()
  if message.reply_to_message and message.reply_to_message.from_user:
    return str(message.reply_to_message.from_user.id), args[1:]
  if len(args) >= 2 and args[1].lstrip("-").isdigit():
    return args[1], args[2:]
  return None, []
@bot.message_handler(commands=['givevip'])
def give_vip_admin(message):
  if not is_admin(message):
    return bot.reply_to(message, "❌ У вас нет прав.")
  uid, rest = parse_admin_target(message)
  if not uid:
    return bot.reply_to(
      message,
      "❗️ Пример: `/givevip ID Дни`\nНапр: `/givevip 5378591975 30`\nИли ответь на сообщение человека: `/givevip 7`",
      parse_mode="Markdown"
    )
  days = 30
  if rest:
    if not rest[0].isdigit() or int(rest[0]) <= 0 or int(rest[0]) > 3650:
      return bot.reply_to(message, "❗️ Дни — число от 1 до 3650.")
    days = int(rest[0])
  set_vip_status(uid, duration_days=days)
  bot.reply_to(message, f"✅ Пользователю {uid} выдан VIP на {days} дн.\n{format_vip_status(uid)}")
  try:
    bot.send_message(int(uid), f"🎁 Вам выдан VIP статус на {days} дн.!\n{format_vip_status(uid)}")
  except Exception:
    pass
@bot.message_handler(commands=['takevip'])
def take_vip_admin(message):
  if not is_admin(message):
    return bot.reply_to(message, "❌ У вас нет прав.")
  uid, _ = parse_admin_target(message)
  if not uid:
    return bot.reply_to(message, "❗️ Пример: `/takevip ID` (или ответом на сообщение)", parse_mode="Markdown")
  set_vip_status(uid, remove=True)
  bot.reply_to(message, f"❌ VIP статус пользователя {uid} отозван.")
  try:
    bot.send_message(int(uid), "⚠️ Ваш VIP статус был отозван администратором.")
  except Exception:
    pass
@bot.message_handler(commands=['vipinfo'])
def vip_info_admin(message):
  if not is_admin(message):
    return bot.reply_to(message, "❌ У вас нет прав.")
  uid, _ = parse_admin_target(message)
  if not uid:
    return bot.reply_to(message, "❗️ Пример: `/vipinfo ID`", parse_mode="Markdown")
  bot.reply_to(message, f"Пользователь {uid}:\n{format_vip_status(uid)}")
@bot.message_handler(commands=['viplist'])
def vip_list_admin(message):
  if not is_admin(message):
    return bot.reply_to(message, "❌ У вас нет прав.")
  lines = []
  for uid in list(user_settings.keys()):
    if is_user_vip(uid):
      lines.append(f"• `{uid}` — до {time.strftime('%d.%m.%Y %H:%M', time.localtime(get_vip_expires(uid)))}")
  bot.reply_to(
    message,
    "👑 **Активные VIP:**\n" + ("\n".join(lines) if lines else "Пока нет."),
    parse_mode="Markdown"
  )
@bot.message_handler(commands=['lyrics'])
def lyrics_command(message):
  register_user(message.chat.id)
  args = message.text.split(maxsplit=1)
  if len(args) < 2:
    return bot.reply_to(message, "❗️ Пример: `/lyrics Artist - Название`", parse_mode="Markdown")
  status = bot.reply_to(message, "🔍 Ищу текст...")
  def worker():
    text = fetch_lyrics(args[1])
    if not text:
      token = _new_transcribe_token(args[1])
      markup = InlineKeyboardMarkup()
      markup.add(InlineKeyboardButton("🎤 Распознать текст из аудио", callback_data=f"whisperlyr_{token}"))
      bot.edit_message_text(
        "❌ Текст в базе не найден.\n\n"
        "Могу распознать его прямо из аудио через Whisper: скачаю трек, распознаю вокал "
        "и пришлю синхронизированный LRC. Это займёт несколько минут.",
        message.chat.id, status.message_id, reply_markup=markup,
      )
      return
    chunks = [text[i:i + 3900] for i in range(0, len(text), 3900)][:3]
    bot.edit_message_text(f"📜 {args[1]}\n\n{chunks[0]}", message.chat.id, status.message_id)
    for chunk in chunks[1:]:
      bot.send_message(message.chat.id, chunk)
  threading.Thread(target=worker, daemon=True).start()
def _new_transcribe_token(query):
  with pending_transcribe_lock:
    while len(pending_transcribe_queries) > 500:
      pending_transcribe_queries.pop(next(iter(pending_transcribe_queries)), None)
    token = hashlib.md5(f"{query}|{time.time()}|{random.random()}".encode("utf-8")).hexdigest()[:16]
    pending_transcribe_queries[token] = query
    return token
def _send_transcribed_lyrics(chat_id, title, payload):
  import io as _io
  lrc = str(payload.get("synced_lyrics") or "").strip()
  if not lrc:
    lrc = "\n".join(
      f"{_format_lrc_timestamp(line.get('t', 0))}{line.get('text', '')}"
      for line in payload.get("lines", []) if isinstance(line, dict)
    )
  plain = str(payload.get("plain") or _lrc_to_plain_text(lrc) or "").strip()
  safe_name = re.sub(r"[^\w\- ]+", "", str(title or "track"), flags=re.UNICODE).strip()[:60] or "track"
  try:
    bot.send_document(
      chat_id,
      document=_io.BytesIO(lrc.encode("utf-8")),
      file_name=f"{safe_name}.lrc",
      caption=f"🎤 Текст распознан из аудио: {str(title)[:120]}",
    )
  except Exception as e:
    print(f"Не удалось отправить .lrc файл: {e!r}")
  if plain:
    chunks = [plain[i:i + 3900] for i in range(0, len(plain), 3900)][:3]
    for chunk in chunks:
      bot.send_message(chat_id, chunk)
def _transcribe_query_and_send(chat_id, status_msg_id, query):
  try:
    tracks = cached_unified_music_search(query, 10)
    if not tracks:
      bot.edit_message_text("❌ Не нашёл трек по этому запросу, чтобы распознать текст.", chat_id, status_msg_id)
      return
    track = tracks[0]
    try:
      duration = float(track.get("duration") or 0)
    except (TypeError, ValueError):
      duration = 0
    if duration > TRANSCRIBE_MAX_DURATION:
      bot.edit_message_text("❌ Этот трек слишком длинный для распознавания текста из аудио.", chat_id, status_msg_id)
      return
    cache_key = _lyrics_cache_key(track.get("title", ""), track.get("uploader", ""), track.get("duration"), track.get("url", "")) + "|whisper"
    payload = _lyrics_cache_get(cache_key)
    if not payload:
      payload = _transcribe_track_payload(track, cache_key)
    if not payload:
      bot.edit_message_text(
        "❌ Не удалось распознать вокал в этом аудио — возможно, это инструментал или слишком шумная запись.",
        chat_id, status_msg_id,
      )
      return
    try:
      bot.edit_message_text(f"✅ Текст распознан из аудио: {str(track.get('title', ''))[:120]}", chat_id, status_msg_id)
    except Exception:
      pass
    _send_transcribed_lyrics(chat_id, track.get("title", query), payload)
  except Exception as e:
    report_error(f"Ошибка транскрипции по запросу {query!r}", e)
    reason = explain_error(e)
    text = "❌ Не удалось распознать текст из аудио."
    if reason:
      text += f"\n{reason}"
    try:
      bot.edit_message_text(text, chat_id, status_msg_id)
    except Exception:
      pass
@bot.callback_query_handler(func=lambda call: call.data.startswith("whisperlyr_"))
def handle_transcribe_lyrics_callback(call):
  token = call.data.replace("whisperlyr_", "", 1)
  with pending_transcribe_lock:
    query = pending_transcribe_queries.pop(token, None)
  if not query:
    return bot.answer_callback_query(call.id, "Эта кнопка устарела. Запусти /lyrics ещё раз.", show_alert=True)
  register_user(call.message.chat.id)
  if not check_user_subscription(call.from_user.id):
    bot.answer_callback_query(call.id, "❌ Сначала подпишись на группу", show_alert=True)
    send_subscription_prompt(call.message.chat.id)
    return
  bot.answer_callback_query(call.id, "🎤 Распознаю текст из аудио…")
  try:
    bot.edit_message_text(
      "🎤 Скачиваю трек и распознаю текст из аудио…\nЭто может занять несколько минут — результат пришлю сюда же.",
      call.message.chat.id, call.message.message_id,
    )
  except Exception:
    pass
  threading.Thread(
    target=_transcribe_query_and_send,
    args=(call.message.chat.id, call.message.message_id, query),
    daemon=True,
  ).start()
@bot.message_handler(commands=['transcribe'])
def transcribe_command(message):
  register_user(message.chat.id)
  args = message.text.split(maxsplit=1)
  if len(args) < 2:
    return bot.reply_to(
      message,
      "❗️ Пример: `/transcribe Artist - Название`\nИли пришли ссылку на трек/видео после команды.",
      parse_mode="Markdown",
    )
  if not check_user_subscription(message.from_user.id):
    send_subscription_prompt(message.chat.id)
    return
  status = bot.reply_to(message, "🎤 Ищу трек и распознаю текст из аудио… Это может занять несколько минут.")
  threading.Thread(
    target=_transcribe_query_and_send,
    args=(message.chat.id, status.message_id, args[1]),
    daemon=True,
  ).start()
def get_settings_keyboard(user_id):
  user_key = str(user_id)
  if user_key not in user_settings or not isinstance(user_settings[user_key], dict):
    user_settings[user_key] = {"search_limit": 10}
  max_limit = max_search_limit(user_id)
  limit = min(max_limit, int(user_settings[user_key].get("search_limit", 10)))
  markup = InlineKeyboardMarkup()
  total_blocks = max_limit // 5
  filled_blocks = min(total_blocks, limit // 5)
  slider_text = "🟦" * filled_blocks + "⬜️" * (total_blocks - filled_blocks)
  markup.row(
    InlineKeyboardButton("➖", callback_data="setslider_minus"),
    InlineKeyboardButton(f"{limit} треков", callback_data="ignore"),
    InlineKeyboardButton("➕", callback_data="setslider_plus")
  )
  markup.row(InlineKeyboardButton(f"Шкала: {slider_text}", callback_data="ignore"))
  return markup
@bot.message_handler(commands=['settings'])
def settings_command(message):
  register_user(message.chat.id)
  user_id = message.from_user.id
  note = "до 50 треков (VIP)" if is_user_vip(user_id) else "до 25 треков (с VIP — до 50)"
  bot.reply_to(
    message,
    f"⚙️ **Настройки поиска**\n\nС помощью ползунка ниже выбери количество треков на одной странице: {note}",
    parse_mode="Markdown",
    reply_markup=get_settings_keyboard(user_id)
  )
@bot.callback_query_handler(func=lambda call: call.data.startswith("setslider_"))
def handle_slider_callback(call):
  user_id = call.from_user.id
  user_key = str(user_id)
  if user_key not in user_settings or not isinstance(user_settings[user_key], dict):
    user_settings[user_key] = {"search_limit": 10}
  max_limit = max_search_limit(user_id)
  current_limit = min(max_limit, int(user_settings[user_key].get("search_limit", 10)))
  action = call.data.split("_")[1]
  if action == "minus":
    new_limit = max(5, current_limit - 5)
  else:
    new_limit = min(max_limit, current_limit + 5)
  if new_limit != user_settings[user_key].get("search_limit"):
    user_settings[user_key]["search_limit"] = new_limit
    request_save()
    try:
      bot.edit_message_reply_markup(
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        reply_markup=get_settings_keyboard(user_id)
      )
    except Exception:
      pass
  bot.answer_callback_query(call.id)
@bot.callback_query_handler(func=lambda call: call.data == "ignore")
def handle_ignore(call):
  bot.answer_callback_query(call.id)
@bot.message_handler(commands=['clearcache'])
def clear_bot_cache(message):
  if is_admin(message):
    audio_cache.clear()
    save_all_data()
    bot.reply_to(message, "✅ Кэш треков успешно очищен!")
  else:
    bot.reply_to(message, "❌ У вас нет прав для этой команды.")
@bot.my_chat_member_handler()
def handle_chat_member(message):
  chat_id = message.chat.id
  new_status = message.new_chat_member.status
  if new_status in ['kicked', 'left']:
    pass
  elif new_status == 'member':
    register_user(chat_id)
BAD_WORDS = ("slowed", "sped up", "speed up", "speedup", "nightcore", "remix",
             "reverb", "cover", "mashup", "bass boosted", "8d", "karaoke", "instrumental")
NOISE_TOKENS = {"official", "audio", "video", "lyrics", "lyric", "feat", "ft", "prod",
        "music", "new", "hd", "hq", "free", "download", "full"}
GENERIC_SEARCH_TOKENS = {
  "i", "a", "an", "the", "to", "go", "of", "my", "your", "you", "me",
  "we", "us", "he", "she", "it", "is", "are", "am", "be", "do", "does",
  "did", "not", "no", "and", "or", "in", "on", "at", "for", "with", "from",
  "by", "up", "down", "out", "into", "when", "where", "what", "who", "how",
}
UNREQUESTED_VERSION_TAGS = (
  "bass boost", "bassboost", "bass boosted", "slowed", "sped up", "speed up",
  "speedup", "nightcore", "remix", "rmx", "reverb", "cover", "mashup",
  "karaoke", "instrumental", "8d audio", "8d",
)
WEAK_SCORE = 11
_LAYOUT_EN = "qwertyuiop[]asdfghjkl;'zxcvbnm,./"
_LAYOUT_RU = "йцукенгшщзхъфывапролджэячсмитьбю."
EN2RU = str.maketrans(_LAYOUT_EN, _LAYOUT_RU)
_TRANSLIT = {
  "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
  "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
  "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
  "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}
def entry_url(item):
  return item.get("webpage_url") or item.get("original_url") or item.get("url")
def norm_text(s):
  s = (s or "").casefold().replace("ё", "е")
  s = re.sub(r"[^\w\s]", " ", s)
  return " ".join(s.split())
def _query_tokens(q):
  tokens = [t for t in norm_text(q).split() if t not in NOISE_TOKENS]
  return tokens or norm_text(q).split()
def _match_one(track, q_norm, q_tokens):
  from difflib import SequenceMatcher
  title_n = norm_text(track.get("title"))
  up_n = norm_text(track.get("uploader"))
  text = (up_n + " " + title_n).strip()
  hay = set(text.split())
  matched = 0
  for tok in q_tokens:
    if tok in hay or (len(tok) >= 3 and any(h.startswith(tok) for h in hay)):
      matched += 1
  coverage = matched / max(1, len(q_tokens))
  score = coverage * 10
  if q_norm and q_norm in title_n:
    score += 5
  elif q_norm and q_norm in text:
    score += 4
  if q_norm and title_n == q_norm:
    score += 4
  elif q_norm and title_n.startswith(q_norm):
    score += 2
  score += SequenceMatcher(None, q_norm, title_n).ratio() * 3
  score += SequenceMatcher(None, q_norm, text).ratio() * 2
  if coverage < 0.5:
    score -= 5
  return score
def score_tracks(entries, queries):
  if isinstance(queries, str):
    queries = [queries]
  prepared = []
  for i, qs in enumerate(queries):
    qn = norm_text(qs)
    if qn:
      prepared.append((qn, _query_tokens(qs), 1.0 if i == 0 else 0.8))
  if not prepared:
    return [(0, t) for t in (entries or []) if t]
  all_q = " ".join(p[0] for p in prepared)
  scored = []
  for pos, t in enumerate(entries or []):
    if not t:
      continue
    score = max(_match_one(t, qn, toks) * w for qn, toks, w in prepared)
    title = (t.get("title") or "").casefold()
    for w in BAD_WORDS:
      if w in title and w not in all_q:
        score -= 6
    dur = t.get("duration")
    if dur and (dur < 60 or dur > 900):
      score -= 8
    score -= pos * 0.05
    scored.append((score, t))
  scored.sort(key=lambda x: x[0], reverse=True)
  return scored
def rank_tracks(entries, query):
  return [t for _, t in score_tracks(entries, query)]
def _query_token_matches(token, words):
  from difflib import SequenceMatcher
  if token in words:
    return True
  if len(token) < 3:
    return False
  for word in words:
    if len(word) < 3 or abs(len(word) - len(token)) > 2:
      continue
    if SequenceMatcher(None, token, word).ratio() >= 0.82:
      return True
  return False
def _has_unrequested_version_tag(track, query):
  title = f" {norm_text(track.get('title'))} "
  query_text = f" {norm_text(query)} "
  for tag in UNREQUESTED_VERSION_TAGS:
    tag_norm = norm_text(tag)
    if f" {tag_norm} " in title and f" {tag_norm} " not in query_text:
      return True
  return False
def _track_matches_track_query(track, query):
  tokens = _query_tokens(query)
  if not tokens:
    return True
  significant = [token for token in tokens if token not in GENERIC_SEARCH_TOKENS]
  if not significant:
    significant = tokens
  title_words = set(norm_text(track.get("title")).split())
  artist_words = set(norm_text(track.get("uploader")).split())
  all_words = title_words | artist_words
  matched_significant = sum(
    _query_token_matches(token, all_words) for token in significant
  )
  required_matches = max(1, int(len(significant) * 0.8 + 0.999999))
  if matched_significant < required_matches:
    return False
  if _has_unrequested_version_tag(track, query):
    return False
  return True
def _track_matches_track_query_relaxed(track, query):
  tokens = _query_tokens(query)
  if not tokens:
    return False
  significant = [token for token in tokens if token not in GENERIC_SEARCH_TOKENS]
  if not significant:
    significant = tokens
  title_words = set(norm_text(track.get("title")).split())
  artist_words = set(norm_text(track.get("uploader")).split())
  all_words = title_words | artist_words
  matched = sum(_query_token_matches(token, all_words) for token in significant)
  required = len(significant) if len(significant) <= 2 else max(2, (len(significant) * 2 + 2) // 3)
  if matched < required or _has_unrequested_version_tag(track, query):
    return False
  return True
def dedupe_ranked_titles(scored_tracks):
  result = []
  seen_titles = set()
  for score, track in scored_tracks:
    title = norm_text(track.get("title"))
    if len(title.split()) >= 2:
      if title in seen_titles:
        continue
      seen_titles.add(title)
    result.append((score, track))
  return result
def dedupe_tracks(tracks):
  seen = set()
  out = []
  for t in tracks:
    k1 = t["url"].split("?")[0].rstrip("/")
    k2 = (norm_text(t.get("title")), norm_text(t.get("uploader")))
    if k1 in seen or k2 in seen:
      continue
    seen.add(k1)
    seen.add(k2)
    out.append(t)
  return out
def _looks_like_wrong_layout(q):
  words = [w for w in re.findall(r"[a-z\[\];',.]+", q.lower()) if len(w) >= 3]
  return bool(words) and all(not re.search(r"[aeiouy]", w) for w in words)
def query_variants(query):
  q = query.strip()
  out = []
  def add(v):
    v = " ".join((v or "").split())
    if v and v.casefold() != q.casefold() and v.casefold() not in [x.casefold() for x in out]:
      out.append(v)
  if re.search(r"[а-яА-ЯёЁ]", q):
    add("".join(_TRANSLIT.get(ch, ch) for ch in q.lower()))
  elif re.search(r"[a-zA-Z]", q) and _looks_like_wrong_layout(q):
    add(q.lower().translate(EN2RU))
  cleaned = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", q)
  cleaned = " ".join(w for w in cleaned.split() if w.casefold().strip(".,") not in NOISE_TOKENS)
  add(cleaned)
  if " - " in q:
    left, right = q.split(" - ", 1)
    add(f"{left} {right}")
    add(f"{right} {left}")
  return out[:3]
AUDIUS_API_BASE = "https://api.audius.co/v1"
AUDIUS_TIMEOUT = 18
AUDIUS_MAX_FILE_BYTES = 100 * 1024 * 1024
def audius_api_json(path, params=None):
  query = urlencode(params or {})
  url = f"{AUDIUS_API_BASE}/{str(path).lstrip('/')}"
  if query:
    url += "?" + query
  request = urllib.request.Request(
    url,
    headers={"User-Agent": "SoundMusicTelegramBot/1.0", "Accept": "application/json"},
  )
  with urllib.request.urlopen(request, timeout=AUDIUS_TIMEOUT) as response:
    raw = response.read(4 * 1024 * 1024 + 1)
  if len(raw) > 4 * 1024 * 1024:
    raise RuntimeError("Audius вернул слишком большой ответ API")
  payload = json.loads(raw.decode("utf-8"))
  if not isinstance(payload, dict) or payload.get("status") not in (None, "success"):
    raise RuntimeError("Audius вернул некорректный ответ")
  return payload
def _audius_data_track(payload):
  data = payload.get("data") if isinstance(payload, dict) else None
  if isinstance(data, list):
    return data[0] if data and isinstance(data[0], dict) else None
  if isinstance(data, dict):
    if isinstance(data.get("track"), dict):
      return data["track"]
    return data
  return None
def audius_artist_name(item):
  user = item.get("user") if isinstance(item.get("user"), dict) else {}
  artists = []
  for artist in item.get("artists") or []:
    if isinstance(artist, dict):
      value = artist.get("name") or artist.get("handle")
      if value:
        artists.append(str(value).strip())
  if artists:
    return ", ".join(dict.fromkeys(x for x in artists if x))[:120]
  return str(user.get("name") or user.get("handle") or item.get("artist_name") or "Неизвестен")[:120]
def audius_artwork_url(item):
  artwork = item.get("artwork") or item.get("cover_art") or ""
  if isinstance(artwork, dict):
    artwork = (artwork.get("_480x480") or artwork.get("480x480") or
                   artwork.get("_1000x1000") or artwork.get("1000x1000") or
                   artwork.get("_150x150") or artwork.get("150x150") or "")
  url = str(artwork or "").strip()
  parsed = urlparse(url)
  return url[:1000] if parsed.scheme == "https" and parsed.hostname else ""
def audius_track_allowed(item, require_download=True):
  if not isinstance(item, dict):
    return False
  if (item.get("is_available") is False or item.get("is_deleted") is True
      or item.get("is_delete") is True or item.get("is_unlisted") is True):
    return False
  if item.get("allowed_api_keys"):
    return False
  if require_download:
    if item.get("is_downloadable") is not True or item.get("is_download_gated") is True:
      return False
    if item.get("download_conditions") not in (None, {}, [], ""):
      return False
  else:
    if item.get("is_streamable") is not True or item.get("is_stream_gated") is True:
      return False
    if item.get("stream_conditions") not in (None, {}, [], ""):
      return False
  return True
def audius_candidate(item):
  if not isinstance(item, dict):
    return None
  track_id = str(item.get("id") or "").strip()
  title = str(item.get("title") or "").strip()
  permalink = str(item.get("permalink") or "").strip()
  if permalink.startswith("/"):
    permalink = "https://audius.co" + permalink
  parsed = urlparse(permalink)
  host = (parsed.hostname or "").lower()
  if not track_id or not title or parsed.scheme != "https" or not (host == "audius.co" or host.endswith(".audius.co")):
    return None
  try:
    duration = int(float(item.get("duration"))) if item.get("duration") is not None else None
  except (TypeError, ValueError):
    duration = None
  return {
    "url": permalink,
    "title": title[:180],
    "uploader": audius_artist_name(item),
    "thumbnail": audius_artwork_url(item),
    "duration": duration,
    "source": "audius",
    "audius_id": track_id,
  }
def _audius_search_raw(query, count=40):
  payload = audius_api_json("/tracks/search", {"query": query, "limit": min(50, max(1, int(count)))})
  entries = payload.get("data") or []
  if isinstance(entries, dict):
    entries = entries.get("tracks") or []
  return [item for item in entries if isinstance(item, dict)] if isinstance(entries, list) else []
def _audius_flat_search(query, count=30, require_download=True):
  try:
    raw_items = _audius_search_raw(query, count)
  except Exception as e:
    print(f"Audius: поиск по запросу «{query}» не удался: {e!r}")
    return []
  tracks = []
  for item in raw_items:
    if not audius_track_allowed(item, require_download=require_download):
      continue
    candidate = audius_candidate(item)
    if candidate:
      tracks.append(candidate)
  return tracks
def _clean_match_value(value):
  tokens = [token for token in norm_text(value).split() if token not in NOISE_TOKENS]
  return " ".join(tokens)
def find_audius_match(track, require_download=True):
  from difflib import SequenceMatcher
  if not isinstance(track, dict):
    return None
  original_title = str(track.get("title") or "").strip()
  original_artist = str(track.get("uploader") or track.get("artist") or "").strip()
  if not original_title:
    return None
  parsed_artist, clean_title = split_artist_title(original_title, original_artist)
  wanted_title = clean_title or original_title
  wanted_artist = parsed_artist or original_artist
  queries = []
  for value in (f"{wanted_artist} {wanted_title}".strip(), wanted_title, *query_variants(wanted_title)):
    value = " ".join(str(value or "").split())
    if value and value.casefold() not in {q.casefold() for q in queries}:
      queries.append(value)
  queries = queries[:4]
  raw_items = []
  seen_ids = set()
  for query in queries:
    try:
      entries = _audius_search_raw(query, 50)
    except Exception as e:
      print(f"Audius: резервный поиск по «{query}» не удался: {e!r}")
      continue
    for item in entries:
      item_id = str(item.get("id") or "")
      if item_id and item_id not in seen_ids:
        seen_ids.add(item_id)
        raw_items.append(item)
  target_title = _clean_match_value(wanted_title)
  target_artist = _clean_match_value(wanted_artist)
  try:
    target_duration = int(float(track.get("duration"))) if track.get("duration") is not None else None
  except (TypeError, ValueError):
    target_duration = None
  ranked = []
  for item in raw_items:
    if not audius_track_allowed(item, require_download=require_download):
      continue
    candidate = audius_candidate(item)
    if not candidate:
      continue
    candidate_title = _clean_match_value(candidate["title"])
    candidate_artist = _clean_match_value(candidate["uploader"])
    title_ratio = SequenceMatcher(None, target_title, candidate_title).ratio() if target_title else 0.0
    artist_ratio = SequenceMatcher(None, target_artist, candidate_artist).ratio() if target_artist and candidate_artist else 0.0
    target_tokens = set(target_title.split())
    candidate_tokens = set(candidate_title.split())
    token_ratio = len(target_tokens & candidate_tokens) / max(1, len(target_tokens | candidate_tokens))
    title_score = title_ratio * 0.75 + token_ratio * 0.25
    if title_score < 0.68:
      continue
    if target_artist and candidate_artist and artist_ratio < 0.25 and title_score < 0.88:
      continue
    duration_penalty = 0.0
    candidate_duration = candidate.get("duration")
    if target_duration and candidate_duration:
      difference_ratio = abs(target_duration - candidate_duration) / max(1, target_duration)
      if difference_ratio > 0.45 and title_score < 0.94:
        continue
      duration_penalty = min(25.0, difference_ratio * 30.0)
    score = title_score * 100 + artist_ratio * 22 - duration_penalty
    ranked.append((score, candidate))
  if not ranked:
    return None
  ranked.sort(key=lambda pair: pair[0], reverse=True)
  best_score, best = ranked[0]
  if best_score < 70:
    return None
  return best
def _get_audius_track_details(track_id):
  payload = audius_api_json(f"/tracks/{track_id}")
  item = _audius_data_track(payload)
  if not isinstance(item, dict):
    raise RuntimeError("Audius не вернул данные трека")
  return item
def download_audius_track(track, workdir):
  track_id = str((track or {}).get("audius_id") or "").strip()
  if not track_id:
    raise RuntimeError("Не удалось определить ID трека Audius")
  raw = (track or {}).get("audius_raw")
  if not isinstance(raw, dict):
    raw = _get_audius_track_details(track_id)
  if not audius_track_allowed(raw, require_download=True):
    raise RuntimeError("Audius не разрешает скачивание этой версии трека")
  url = f"{AUDIUS_API_BASE}/tracks/{track_id}/download"
  request = urllib.request.Request(
    url,
    headers={"User-Agent": "SoundMusicTelegramBot/1.0", "Accept": "audio/*,application/octet-stream;q=0.9,*/*;q=0.5"},
  )
  filename = os.path.join(workdir, f"audius_{re.sub(r'[^a-zA-Z0-9_-]+', '_', track_id)[:60]}.mp3")
  written = 0
  try:
    with urllib.request.urlopen(request, timeout=60) as response:
      content_type = (response.headers.get("Content-Type") or "").lower()
      content_length = response.headers.get("Content-Length")
      if content_length and content_length.isdigit() and int(content_length) > AUDIUS_MAX_FILE_BYTES:
        raise RuntimeError("Файл Audius слишком большой")
      first_chunk = response.read(2048)
      if ("json" in content_type or "text/html" in content_type
          or first_chunk.lstrip().startswith((b"{", b"[", b"<!DOCTYPE", b"<html"))):
        raise RuntimeError("Audius не выдал аудиофайл для этой версии")
      extension = ".mp3"
      disposition = response.headers.get("Content-Disposition") or ""
      match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disposition, re.I)
      if match:
        ext = os.path.splitext(match.group(1).strip())[1].lower()
        if re.fullmatch(r"\.[a-z0-9]{1,6}", ext):
          extension = ext
      if "audio/mp4" in content_type:
        extension = ".m4a"
      elif "audio/ogg" in content_type:
        extension = ".ogg"
      elif "audio/flac" in content_type:
        extension = ".flac"
      elif "audio/wav" in content_type or "audio/x-wav" in content_type:
        extension = ".wav"
      filename = os.path.splitext(filename)[0] + extension
      with open(filename, "wb") as output:
        if first_chunk:
          output.write(first_chunk)
          written += len(first_chunk)
        while True:
          chunk = response.read(1024 * 1024)
          if not chunk:
            break
          written += len(chunk)
          if written > AUDIUS_MAX_FILE_BYTES:
            raise RuntimeError("Файл Audius превысил допустимый размер")
          output.write(chunk)
    if not os.path.exists(filename) or os.path.getsize(filename) < 1024:
      raise RuntimeError("Audius вернул пустой или неполный аудиофайл")
  except Exception:
    try:
      if os.path.exists(filename):
        os.remove(filename)
    except OSError:
      pass
    raise
  artist = audius_artist_name(raw)
  info = {
    "id": track_id,
    "title": str(raw.get("title") or track.get("title") or "Без названия")[:180],
    "uploader": artist,
    "duration": raw.get("duration"),
    "thumbnail": audius_artwork_url(raw),
    "webpage_url": str(raw.get("permalink") or track.get("url") or "https://audius.co"),
    "source": "audius",
    "copyright_line": str(raw.get("copyright_line") or raw.get("copyrightLine") or f"Автор: {artist}")[:250],
  }
  if info["webpage_url"].startswith("/"):
    info["webpage_url"] = "https://audius.co" + info["webpage_url"]
  return info, filename
INTERNET_ARCHIVE_BASE = "https://archive.org"
INTERNET_ARCHIVE_TIMEOUT = 18
INTERNET_ARCHIVE_MAX_FILE_BYTES = 100 * 1024 * 1024
INTERNET_ARCHIVE_CACHE_TTL = 300
INTERNET_ARCHIVE_AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wav"}
INTERNET_ARCHIVE_ALLOWED_LICENSES = {
  "publicdomain/zero/1.0",
  "licenses/by/2.0",
  "licenses/by/2.5",
  "licenses/by/3.0",
  "licenses/by/4.0",
}
internet_archive_metadata_cache = {}
internet_archive_metadata_lock = threading.Lock()
def _internet_archive_text(value, default=""):
  if isinstance(value, (list, tuple)):
    for item in value:
      text = str(item or "").strip()
      if text:
        return text
    return default
  if isinstance(value, dict):
    value = value.get("name") or value.get("value") or ""
  text = str(value or "").strip()
  return text or default
def internet_archive_license_allowed(license_url):
  parsed = urlparse(str(license_url or "").strip())
  host = (parsed.hostname or "").lower()
  license_path = parsed.path.strip("/").lower()
  return (
    parsed.scheme in ("http", "https")
    and host in ("creativecommons.org", "www.creativecommons.org")
    and license_path in INTERNET_ARCHIVE_ALLOWED_LICENSES
  )
def internet_archive_json(path, params=None, max_bytes=8 * 1024 * 1024):
  url = f"{INTERNET_ARCHIVE_BASE}/{str(path).lstrip('/')}"
  if params:
    url += "?" + urlencode(params, doseq=True)
  request = urllib.request.Request(
    url,
    headers={
      "User-Agent": "SoundMusicTelegramBot/1.0",
      "Accept": "application/json",
    },
  )
  with urllib.request.urlopen(request, timeout=INTERNET_ARCHIVE_TIMEOUT) as response:
    raw = response.read(max_bytes + 1)
  if len(raw) > max_bytes:
    raise RuntimeError("Internet Archive вернул слишком большой ответ")
  payload = json.loads(raw.decode("utf-8"))
  if not isinstance(payload, dict):
    raise RuntimeError("Internet Archive вернул некорректный ответ")
  return payload
def internet_archive_metadata(identifier, use_cache=True):
  identifier = str(identifier or "").strip()
  if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", identifier):
    raise RuntimeError("Некорректный идентификатор Internet Archive")
  now = time.time()
  if use_cache:
    with internet_archive_metadata_lock:
      cached = internet_archive_metadata_cache.get(identifier)
      if cached and now - cached[0] < INTERNET_ARCHIVE_CACHE_TTL:
        return cached[1]
  payload = internet_archive_json(f"metadata/{quote(identifier, safe='')}")
  if not isinstance(payload.get("metadata"), dict) or not isinstance(payload.get("files"), list):
    raise RuntimeError("Internet Archive не вернул метаданные файлов")
  with internet_archive_metadata_lock:
    internet_archive_metadata_cache[identifier] = (now, payload)
    if len(internet_archive_metadata_cache) > 250:
      oldest = min(internet_archive_metadata_cache, key=lambda key: internet_archive_metadata_cache[key][0])
      internet_archive_metadata_cache.pop(oldest, None)
  return payload
def _internet_archive_flag_is_true(value):
  return value is True or str(value or "").strip().lower() in ("1", "true", "yes")
def internet_archive_pick_audio_file(files):
  if not isinstance(files, list):
    return None
  ranked = []
  extension_scores = {
    ".mp3": 100, ".m4a": 90, ".aac": 85, ".ogg": 80,
    ".opus": 78, ".flac": 75, ".wav": 60,
  }
  for item in files:
    if not isinstance(item, dict):
      continue
    name = str(item.get("name") or "").strip()
    if not name or "/" in name or "\\" in name or name.startswith("."):
      continue
    if _internet_archive_flag_is_true(item.get("private")):
      continue
    extension = os.path.splitext(name)[1].lower()
    if extension not in INTERNET_ARCHIVE_AUDIO_EXTENSIONS:
      continue
    try:
      size = int(item.get("size") or 0)
    except (TypeError, ValueError):
      size = 0
    if size > INTERNET_ARCHIVE_MAX_FILE_BYTES:
      continue
    if any(part in name.lower() for part in ("_thumb", "thumbnail", "sample")):
      continue
    ranked.append((extension_scores.get(extension, 0), size, item))
  if not ranked:
    return None
  ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
  return ranked[0][2]
def internet_archive_item_allowed(payload):
  if not isinstance(payload, dict):
    return False
  metadata = payload.get("metadata")
  if not isinstance(metadata, dict):
    return False
  if _internet_archive_text(metadata.get("mediatype")).lower() != "audio":
    return False
  if _internet_archive_flag_is_true(metadata.get("access-restricted-item")) or _internet_archive_flag_is_true(metadata.get("is_dark")):
    return False
  license_url = _internet_archive_text(metadata.get("licenseurl"))
  if not internet_archive_license_allowed(license_url):
    return False
  rights = _internet_archive_text(metadata.get("rights")).casefold()
  if any(term in rights for term in ("all rights reserved", "no redistribution", "not for redistribution")):
    return False
  return internet_archive_pick_audio_file(payload.get("files")) is not None
def _internet_archive_duration(value):
  value = _internet_archive_text(value)
  if not value:
    return None
  try:
    if ":" in value:
      parts = [float(part) for part in value.split(":")]
      seconds = 0.0
      for part in parts:
        seconds = seconds * 60 + part
    else:
      seconds = float(value)
    return int(seconds) if 0 < seconds < 24 * 60 * 60 else None
  except (TypeError, ValueError):
    return None
def internet_archive_candidate(identifier, payload):
  if not internet_archive_item_allowed(payload):
    return None
  metadata = payload["metadata"]
  audio_file = internet_archive_pick_audio_file(payload.get("files"))
  if not audio_file:
    return None
  identifier = str(metadata.get("identifier") or identifier or "").strip()
  if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", identifier):
    return None
  license_url = _internet_archive_text(metadata.get("licenseurl"))
  title = _internet_archive_text(metadata.get("title"), "Без названия")
  artist = _internet_archive_text(
    metadata.get("creator") or metadata.get("artist") or metadata.get("contributor"),
    "Неизвестный автор",
  )
  duration = _internet_archive_duration(metadata.get("runtime") or audio_file.get("length"))
  return {
    "url": f"{INTERNET_ARCHIVE_BASE}/details/{identifier}",
    "title": title[:180],
    "uploader": artist[:120],
    "thumbnail": f"{INTERNET_ARCHIVE_BASE}/services/img/{quote(identifier, safe='')}",
    "duration": duration,
    "source": "internet_archive",
    "ia_identifier": identifier,
    "ia_file_name": str(audio_file.get("name"))[:240],
    "license_url": license_url[:500],
  }
def _internet_archive_search_raw(query, count=30):
  cleaned = re.sub(r"[^\w\s&'’-]", " ", str(query or ""), flags=re.UNICODE)
  cleaned = " ".join(cleaned.split())[:120]
  if not cleaned:
    return []
  search_expression = f'mediatype:audio AND "{cleaned.replace(chr(34), " ")}"'
  params = [
    ("q", search_expression),
    ("fl[]", "identifier"),
    ("fl[]", "title"),
    ("fl[]", "creator"),
    ("fl[]", "licenseurl"),
    ("rows", str(min(50, max(1, int(count))))),
    ("page", "1"),
    ("output", "json"),
  ]
  payload = internet_archive_json("advancedsearch.php", params)
  response = payload.get("response") or {}
  docs = response.get("docs") or []
  return [doc for doc in docs if isinstance(doc, dict) and doc.get("identifier")] if isinstance(docs, list) else []
def _internet_archive_flat_search(query, count=20):
  try:
    docs = _internet_archive_search_raw(query, count)
  except Exception as e:
    print(f"Internet Archive: поиск по запросу «{query}» не удался: {e!r}")
    return []
  identifiers = list(dict.fromkeys(str(doc.get("identifier") or "") for doc in docs))
  identifiers = [value for value in identifiers if re.fullmatch(r"[A-Za-z0-9._-]{1,120}", value)]
  if not identifiers:
    return []
  found = []
  def load_candidate(identifier):
    try:
      payload = internet_archive_metadata(identifier)
      return internet_archive_candidate(identifier, payload)
    except Exception as e:
      print(f"Internet Archive: не удалось проверить «{identifier}»: {e!r}")
      return None
  identifiers = identifiers[:10]
  with ThreadPoolExecutor(max_workers=min(5, len(identifiers))) as pool:
    for candidate in pool.map(load_candidate, identifiers):
      if candidate:
        found.append(candidate)
  return found
def find_internet_archive_match(track):
  from difflib import SequenceMatcher
  if not isinstance(track, dict):
    return None
  original_title = str(track.get("title") or "").strip()
  original_artist = str(track.get("uploader") or track.get("artist") or "").strip()
  if not original_title:
    return None
  parsed_artist, clean_title = split_artist_title(original_title, original_artist)
  wanted_title = _clean_match_value(clean_title or original_title)
  wanted_artist = _clean_match_value(parsed_artist or original_artist)
  queries = []
  for value in (f"{wanted_artist} {wanted_title}".strip(), wanted_title, *query_variants(wanted_title)):
    value = " ".join(str(value or "").split())
    if value and value.casefold() not in {item.casefold() for item in queries}:
      queries.append(value)
  candidates = []
  seen = set()
  for query in queries[:2]:
    for candidate in _internet_archive_flat_search(query, 15):
      identifier = candidate.get("ia_identifier")
      if identifier and identifier not in seen:
        seen.add(identifier)
        candidates.append(candidate)
  try:
    wanted_duration = int(float(track.get("duration"))) if track.get("duration") is not None else None
  except (TypeError, ValueError):
    wanted_duration = None
  ranked = []
  for candidate in candidates:
    candidate_title = _clean_match_value(candidate.get("title"))
    candidate_artist = _clean_match_value(candidate.get("uploader"))
    title_ratio = SequenceMatcher(None, wanted_title, candidate_title).ratio() if wanted_title and candidate_title else 0.0
    title_tokens = set(wanted_title.split())
    candidate_tokens = set(candidate_title.split())
    token_ratio = len(title_tokens & candidate_tokens) / max(1, len(title_tokens | candidate_tokens))
    title_score = title_ratio * 0.75 + token_ratio * 0.25
    artist_ratio = SequenceMatcher(None, wanted_artist, candidate_artist).ratio() if wanted_artist and candidate_artist else 0.0
    if title_score < 0.76:
      continue
    if wanted_artist and candidate_artist and artist_ratio < 0.25 and title_score < 0.92:
      continue
    try:
      candidate_duration = int(candidate.get("duration")) if candidate.get("duration") is not None else None
    except (TypeError, ValueError):
      candidate_duration = None
    duration_penalty = 0.0
    if wanted_duration and candidate_duration:
      difference = abs(wanted_duration - candidate_duration) / max(1, wanted_duration)
      if difference > 0.40 and title_score < 0.94:
        continue
      duration_penalty = min(25.0, difference * 30.0)
    score = title_score * 100 + artist_ratio * 20 - duration_penalty
    ranked.append((score, candidate))
  if not ranked:
    return None
  ranked.sort(key=lambda pair: pair[0], reverse=True)
  return ranked[0][1] if ranked[0][0] >= 76 else None
def download_internet_archive_track(track, workdir):
  identifier = str((track or {}).get("ia_identifier") or "").strip()
  if not identifier:
    parsed = urlparse(str((track or {}).get("url") or ""))
    parts = [part for part in parsed.path.split("/") if part]
    identifier = parts[1] if len(parts) >= 2 and parts[0] == "details" else ""
  payload = internet_archive_metadata(identifier, use_cache=False)
  candidate = internet_archive_candidate(identifier, payload)
  if not candidate:
    raise RuntimeError("Internet Archive не подтвердил открытую лицензию или доступный аудиофайл")
  requested_name = str((track or {}).get("ia_file_name") or "").strip()
  audio_file = None
  if requested_name:
    audio_file = next(
      (item for item in payload.get("files", [])
             if isinstance(item, dict) and item.get("name") == requested_name
             and item.get("name") == candidate.get("ia_file_name")),
      None,
    )
  if not audio_file:
    audio_file = internet_archive_pick_audio_file(payload.get("files"))
  if not audio_file:
    raise RuntimeError("В Internet Archive не найден подходящий аудиофайл")
  file_name = str(audio_file.get("name") or "")
  if not file_name or "/" in file_name or "\\" in file_name:
    raise RuntimeError("Некорректное имя файла Internet Archive")
  extension = os.path.splitext(file_name)[1].lower()
  if extension not in INTERNET_ARCHIVE_AUDIO_EXTENSIONS:
    raise RuntimeError("Формат файла Internet Archive не поддерживается")
  url = (
    f"{INTERNET_ARCHIVE_BASE}/download/{quote(identifier, safe='')}/"
    f"{quote(file_name, safe='')}"
  )
  request = urllib.request.Request(
    url,
    headers={"User-Agent": "SoundMusicTelegramBot/1.0", "Accept": "audio/*,application/octet-stream;q=0.9,*/*;q=0.5"},
  )
  filename = os.path.join(workdir, f"internet_archive_{identifier[:50]}{extension}")
  written = 0
  try:
    with urllib.request.urlopen(request, timeout=60) as response:
      content_type = (response.headers.get("Content-Type") or "").lower()
      content_length = response.headers.get("Content-Length")
      if content_length and content_length.isdigit() and int(content_length) > INTERNET_ARCHIVE_MAX_FILE_BYTES:
        raise RuntimeError("Файл Internet Archive слишком большой")
      first_chunk = response.read(2048)
      if ("text/html" in content_type or "json" in content_type
          or first_chunk.lstrip().startswith((b"{", b"[", b"<!DOCTYPE", b"<html"))):
        raise RuntimeError("Internet Archive не выдал аудиофайл")
      with open(filename, "wb") as output:
        if first_chunk:
          output.write(first_chunk)
          written += len(first_chunk)
        while True:
          chunk = response.read(1024 * 1024)
          if not chunk:
            break
          written += len(chunk)
          if written > INTERNET_ARCHIVE_MAX_FILE_BYTES:
            raise RuntimeError("Файл Internet Archive превысил допустимый размер")
          output.write(chunk)
    if not os.path.exists(filename) or os.path.getsize(filename) < 1024:
      raise RuntimeError("Internet Archive вернул пустой или неполный аудиофайл")
  except Exception:
    try:
      if os.path.exists(filename):
        os.remove(filename)
    except OSError:
      pass
    raise
  artist = candidate.get("uploader") or "Неизвестный автор"
  info = {
    "id": identifier,
    "title": candidate.get("title") or "Без названия",
    "uploader": artist,
    "duration": candidate.get("duration"),
    "thumbnail": candidate.get("thumbnail"),
    "webpage_url": candidate.get("url"),
    "source": "internet_archive",
    "license_url": candidate.get("license_url"),
    "copyright_line": f"Автор: {artist}; лицензия: {candidate.get('license_url', '')}"[:400],
  }
  return info, filename
def get_internet_archive_stream_url(identifier, expected_track=None):
  payload = internet_archive_metadata(identifier, use_cache=False)
  candidate = internet_archive_candidate(identifier, payload)
  if not candidate:
    raise RuntimeError("Internet Archive не подтвердил открытую лицензию для воспроизведения")
  _validate_stream_metadata(expected_track, candidate, "Internet Archive")
  file_name = candidate.get("ia_file_name")
  if not file_name:
    raise RuntimeError("Internet Archive не вернул аудиофайл")
  return (
    f"{INTERNET_ARCHIVE_BASE}/download/{quote(identifier, safe='')}/"
    f"{quote(file_name, safe='')}"
  )
def prepare_internet_archive_track(track, workdir, effect="none"):
  info, audio_filename = download_internet_archive_track(track, workdir)
  _original_thumb, thumbnail_filename = get_track_thumbnail(info, audio_filename)
  if effect != "none":
    audio_filename = apply_audio_effect(audio_filename, effect)
  else:
    audio_filename = ensure_telegram_audio(audio_filename)
  audio_filename = compress_audio_if_needed(audio_filename, thumbnail_filename)
  return info, audio_filename, thumbnail_filename
def audius_attribution_caption(info, max_length=900):
  if not isinstance(info, dict):
    return None
  source = str(info.get("source", "")).lower()
  artist = str(info.get("uploader") or "Неизвестный автор").strip()
  permalink = str(info.get("webpage_url") or "").strip()
  if source == "audius":
    permalink = permalink or "https://audius.co"
    return f"Источник: Audius\nИсполнитель: {artist}\nОригинал: {permalink}"[:max_length]
  if source == "internet_archive":
    license_url = str(info.get("license_url") or "").strip()
    permalink = permalink or "https://archive.org"
    return (
      f"Источник: Internet Archive\nАвтор: {artist}\n"
      f"Лицензия: {license_url}\nОригинал: {permalink}"
    )[:max_length]
  return None
def prepare_audius_track(track, workdir, effect="none"):
  info, audio_filename = download_audius_track(track, workdir)
  _original_thumb, thumbnail_filename = get_track_thumbnail(info, audio_filename)
  if effect != "none":
    audio_filename = apply_audio_effect(audio_filename, effect)
  else:
    audio_filename = ensure_telegram_audio(audio_filename)
  audio_filename = compress_audio_if_needed(audio_filename, thumbnail_filename)
  return info, audio_filename, thumbnail_filename
def _is_youtube_bot_check_error(e):
  """Проверка ошибки YouTube «Sign in to confirm you're not a bot»."""
  return bool(e) and ("sign in to confirm" in str(e).lower() or "not a bot" in str(e).lower())
def _print_youtube_cookies_hint(track_title=""):
  suffix = f" «{track_title}»" if track_title else ""
  print(
    f"⚠️ YouTube блокирует скачивание{suffix}: «Sign in to confirm you're not a bot». "
    "Это стандартная бот-проверка YouTube для серверных IP. \n"
    "Решение: экспортуйте cookies браузера в формат Netscape (cookies.txt). \n"
    "Вариант 1 (файл на диске): задайте YT_COOKIES_FILE=/path/to/cookies.txt. \n"
    "Вариант 2 (текст в переменной окружения, удобно для Render/Docker): "
    "задайте YT_COOKIES_TEXT с содержимым cookies.txt. \n"
    "Подробности: https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp"
  )
def prepare_track_with_fallback(track, workdir, effect="none"):
  source = str((track or {}).get("source") or "soundcloud").lower()
  errors = []
  if source == "soundcloud":
    try:
      return prepare_track_file(track["url"], workdir, effect)
    except Exception as e:
      errors.append(f"SoundCloud: {e}")
      print(f"SoundCloud не смог скачать «{track.get('title', '')}»: {e!r}")
  elif source == "audius":
    try:
      return prepare_audius_track(track, workdir, effect)
    except Exception as e:
      errors.append(f"Audius: {e}")
      print(f"Audius не смог скачать «{track.get('title', '')}»: {e!r}")
  elif source == "internet_archive":
    try:
      return prepare_internet_archive_track(track, workdir, effect)
    except Exception as e:
      errors.append(f"Internet Archive: {e}")
      print(f"Internet Archive не смог скачать «{track.get('title', '')}»: {e!r}")
  elif source == "youtube":
    try:
      return prepare_track_file(track["url"], workdir, effect)
    except Exception as e:
      errors.append(f"YouTube: {e}")
      print(f"YouTube не смог скачать «{track.get('title', '')}»: {e!r}")
      if _is_youtube_bot_check_error(e):
        _print_youtube_cookies_hint(str(track.get("title") or ""))
  else:
    errors.append(f"Неизвестный источник: {source}")
  raise RuntimeError("Не удалось получить аудио из доступных источников. " + " | ".join(errors[-3:]))
def _fallback_track_match_score(reference, candidate):
  from difflib import SequenceMatcher
  if not isinstance(reference, dict) or not isinstance(candidate, dict):
    return None
  ref_title = str(reference.get("title") or "").strip()
  candidate_title = str(candidate.get("title") or "").strip()
  if not ref_title or not candidate_title:
    return None
  ref_artist, ref_song = split_artist_title(ref_title, str(reference.get("uploader") or ""))
  candidate_artist, candidate_song = split_artist_title(
    candidate_title, str(candidate.get("uploader") or "")
  )
  ref_song = _clean_match_value(ref_song or ref_title)
  candidate_song = _clean_match_value(candidate_song or candidate_title)
  if not ref_song or not candidate_song:
    return None
  title_ratio = SequenceMatcher(None, ref_song, candidate_song).ratio()
  ref_tokens = set(ref_song.split())
  candidate_tokens = set(candidate_song.split())
  coverage = len(ref_tokens & candidate_tokens) / max(1, len(ref_tokens))
  exact_title = ref_song == candidate_song
  ref_artist = _clean_match_value(ref_artist or reference.get("uploader") or "")
  candidate_artist = _clean_match_value(candidate_artist or candidate.get("uploader") or "")
  artist_ratio = (
    SequenceMatcher(None, ref_artist, candidate_artist).ratio()
    if ref_artist and candidate_artist else 0.0
  )
  def duration_of(item):
    try:
      value = int(float(item.get("duration")))
      return value if value > 0 else None
    except (TypeError, ValueError):
      return None
  ref_duration = duration_of(reference)
  candidate_duration = duration_of(candidate)
  duration_penalty = 0.0
  if ref_duration and candidate_duration:
    difference = abs(ref_duration - candidate_duration) / max(ref_duration, candidate_duration)
    if difference > 0.35 and not (exact_title and difference <= 0.50):
      return None
    duration_penalty = min(25.0, difference * 35.0)
  if not exact_title and (title_ratio < 0.86 or coverage < 0.75):
    return None
  if ref_artist and candidate_artist and artist_ratio < 0.25 and not exact_title:
    return None
  return title_ratio * 100 + coverage * 12 + artist_ratio * 8 - duration_penalty
def _youtube_alternative_tracks(track, max_candidates=3):
  """Явный YouTube-поиск альтернатив для трека, который не скачался.

  Используется, когда SoundCloud-трек упал (DRM, гео-блок, ошибка).
  Возвращает YouTube-варианты с похожим названием, без строгой проверки автора.
  """
  title = str((track or {}).get("title") or "").strip()
  uploader = str((track or {}).get("uploader") or "").strip()
  if not title:
    return []
  artist, song = split_artist_title(title, uploader)
  queries = []
  for value in (
    " ".join(part for part in (artist, song or title) if part).strip(),
    song or title,
    title,
  ):
    value = " ".join(str(value or "").split())
    if value and value.casefold() not in {item.casefold() for item in queries}:
      queries.append(value)
  ranked = []
  seen_urls = {str((track or {}).get("url") or "").split("?")[0].rstrip("/")}
  for query in queries[:2]:
    try:
      candidates = _youtube_flat_search(query, 15)
    except Exception as e:
      print(f"YouTube-поиск альтернативы по «{query}» не удался: {e!r}")
      continue
    for item in candidates:
      url = str(item.get("url") or "").split("?")[0].rstrip("/")
      if not url or url in seen_urls:
        continue
      seen_urls.add(url)
      item_title = str(item.get("title") or "").strip()
      score = None
      if item_title:
        song_n = norm_text(song or title)
        item_n = norm_text(item_title)
        from difflib import SequenceMatcher
        ratio = SequenceMatcher(None, song_n, item_n).ratio()
        coverage = len(set(song_n.split()) & set(item_n.split())) / max(1, len(set(song_n.split())))
        if ratio >= 0.75 or coverage >= 0.7:
          score = ratio * 100 + coverage * 12
      if score is not None:
        ranked.append((score, item))
  ranked.sort(key=lambda row: row[0], reverse=True)
  return [item for _, item in ranked[:max_candidates]]
def find_related_fallback_tracks(reference, candidates=None, max_candidates=3):
  source_candidates = list(candidates or [])
  ranked = []
  seen_urls = {str((reference or {}).get("url") or "").split("?")[0].rstrip("/")}
  def add_ranked(items):
    for item in items or []:
      if not isinstance(item, dict):
        continue
      url = str(item.get("url") or "").split("?")[0].rstrip("/")
      if not url or url in seen_urls:
        continue
      seen_urls.add(url)
      score = _fallback_track_match_score(reference, item)
      if score is not None:
        ranked.append((score, item))
  add_ranked(source_candidates)
  if candidates is None or len(ranked) < max_candidates:
    title = str((reference or {}).get("title") or "").strip()
    artist, song = split_artist_title(title, str((reference or {}).get("uploader") or ""))
    queries = []
    for query in (" ".join(part for part in (artist, song or title) if part).strip(), song or title):
      query = " ".join(str(query or "").split())
      if query and query.casefold() not in {item.casefold() for item in queries}:
        queries.append(query)
    for query in queries[:2]:
      try:
        fresh = soundcloud_search(query, 25)
        add_ranked(fresh)
      except Exception as e:
        print(f"Резервный поиск похожих версий по «{query}» не удался: {e!r}")
  ranked.sort(key=lambda row: row[0], reverse=True)
  return [item for _, item in ranked[:max_candidates]]
def prepare_track_with_alternates(track, workdir, effect="none", fallback_tracks=None, max_attempts=4):
  errors = []
  candidate_dir = os.path.join(workdir, "candidate_1")
  os.makedirs(candidate_dir, exist_ok=True)
  try:
    info, audio_filename, thumbnail_filename = prepare_track_with_fallback(
      track, candidate_dir, effect
    )
    return track, info, audio_filename, thumbnail_filename
  except Exception as e:
    errors.append(f"выбранный вариант: {e}")
    print(f"Выбранный вариант «{track.get('title', '')}» не скачался: {e!r}")
  # Если трек не скачался и это SoundCloud — сначала попробуем YouTube-альтернативы,
  # затем остальные похожие варианты (SC + YT).
  source = str((track or {}).get("source") or "soundcloud").lower()
  youtube_candidates = _youtube_alternative_tracks(track, max_candidates=5)
  tried_urls = {str((track or {}).get("url") or "").split("?")[0].rstrip("/")}
  for index, candidate in enumerate(youtube_candidates, start=2):
    candidate_url = str(candidate.get("url") or "")
    if candidate_url in tried_urls:
      continue
    tried_urls.add(candidate_url)
    candidate_dir = os.path.join(workdir, f"candidate_{index}")
    os.makedirs(candidate_dir, exist_ok=True)
    try:
      info, audio_filename, thumbnail_filename = prepare_track_with_fallback(
        candidate, candidate_dir, effect
      )
      print(f"YouTube-альтернатива для «{track.get('title', '')}»: «{candidate.get('title', '')}»")
      return candidate, info, audio_filename, thumbnail_filename
    except Exception as e:
      errors.append(f"youtube-альтернатива {index - 1}: {e}")
      print(
        f"Не удалось подготовить YouTube-альтернативу {index - 1} "
        f"«{candidate.get('title', '')}»: {e!r}"
      )
  related = find_related_fallback_tracks(
    track,
    candidates=fallback_tracks,
    max_candidates=max(0, min(5, int(max_attempts) - 1)),
  )
  for index, candidate in enumerate(related, start=2):
    candidate_dir = os.path.join(workdir, f"candidate_{index}")
    os.makedirs(candidate_dir, exist_ok=True)
    try:
      info, audio_filename, thumbnail_filename = prepare_track_with_fallback(
        candidate, candidate_dir, effect
      )
      return candidate, info, audio_filename, thumbnail_filename
    except Exception as e:
      label = str(candidate.get("source") or "неизвестный источник")
      errors.append(f"похожий вариант {index - 1} ({label}): {e}")
      print(
        f"Не удалось подготовить похожий вариант {index - 1} "
        f"«{candidate.get('title', '')}»: {e!r}"
      )
  details = " | ".join(errors[-4:])
  raise RuntimeError(
    "Не удалось скачать выбранный трек или похожие доступные версии. " + details
  )
def _sc_flat_search(query, count):
  ydl_opts = {
    "extract_flat": True, "quiet": True, "no_warnings": True,
    "socket_timeout": 10, "retries": 1, "extractor_retries": 1,
    "ignoreerrors": True,
  }
  with yt_dlp.YoutubeDL(ydl_opts) as ydl:
    result = ydl.extract_info(f"scsearch{count}:{query}", download=False)
  tracks = []
  for item in ((result or {}).get("entries") or []):
    if not item:
      continue
    url = entry_url(item)
    if not url:
      continue
    normalized = normalize_miniapp_track({
      "url": url,
      "title": item.get("title"),
      "uploader": item.get("uploader") or item.get("artist"),
      "thumbnail": best_soundcloud_thumbnail(item),
      "duration": item.get("duration"),
    })
    if normalized:
      tracks.append(normalized)
  return tracks
def soundcloud_search(query, count=30, search_type="track", strict=True):
  query = " ".join((query or "").split())
  if not query:
    return []
  variants = query_variants(query)
  queries = [query] + variants
  raw_tracks = []
  errors = []
  jobs = []
  with ThreadPoolExecutor(max_workers=min(10, len(queries) * 2 + 3)) as pool:
    for value in queries:
      jobs.append((value, "soundcloud", pool.submit(_sc_flat_search, value, count)))
    for value in queries[:2]:
      jobs.append((value, "youtube", pool.submit(_youtube_flat_search, value, min(count, 15))))
    for value, source_name, future in jobs:
      try:
        raw_tracks.extend(future.result() or [])
      except Exception as e:
        errors.append(e)
        print(f"Поиск {source_name} по запросу «{value}» не удался: {e!r}")
  merged = dedupe_tracks(raw_tracks)
  scored = score_tracks(merged, queries)
  if not scored and errors:
    raise RuntimeError("Поиск не удался ни в SoundCloud, ни в YouTube") from errors[0]
  if str(search_type).lower() != "author":
    if strict:
      strict_scored = [
        (score, track) for score, track in scored
        if any(_track_matches_track_query(track, q) for q in queries)
      ]
      target_count = min(5, max(3, count // 12))
      if len(strict_scored) < target_count:
        seen_urls = {
          str(track.get("url") or "").split("?")[0].rstrip("/")
          for _, track in strict_scored
        }
        relaxed_scored = []
        for score, track in scored:
          url = str(track.get("url") or "").split("?")[0].rstrip("/")
          if url and url in seen_urls:
            continue
          if any(_track_matches_track_query_relaxed(track, q) for q in queries):
            relaxed_scored.append((score - 2.5, track))
            if url:
              seen_urls.add(url)
        scored = sorted(strict_scored + relaxed_scored, key=lambda item: item[0], reverse=True)
      else:
        scored = strict_scored
    scored = dedupe_ranked_titles(scored)
  return [track for _, track in scored]
def cached_soundcloud_search(query, count=30, search_type="track", strict=True):
  normalized_query = norm_text(query)
  count = max(1, min(100, int(count)))
  search_type = "author" if str(search_type).lower() == "author" else "track"
  cache_key = (normalized_query, count, search_type, bool(strict))
  now = time.time()
  with search_cache_lock:
    cached = search_results_cache.get(cache_key)
    if cached and now - cached[0] < SEARCH_CACHE_TTL:
      return cached[1]
    if cached:
      search_results_cache.pop(cache_key, None)
  tracks = soundcloud_search(query, count, search_type=search_type, strict=strict)
  if tracks:
    with search_cache_lock:
      search_results_cache[cache_key] = (time.time(), tracks)
      while len(search_results_cache) > 100:
        oldest_key = min(search_results_cache, key=lambda key: search_results_cache[key][0])
        search_results_cache.pop(oldest_key, None)
  return tracks
VIDEO_SEARCH_HOSTS = (
  "youtube.com", "youtu.be", "youtube-nocookie.com",
  "tiktok.com", "instagram.com", "facebook.com", "fb.watch",
  "x.com", "twitter.com", "vimeo.com", "dailymotion.com",
  "rutube.ru", "vk.com", "ok.ru", "twitch.tv"
)
VIDEO_SEARCH_URL_RE = re.compile(r"(?:(?:https?://)?(?:www\.)?[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s<>\"']*)?)", re.I)
VIDEO_QUERY_CACHE = {}
VIDEO_QUERY_CACHE_LOCK = threading.Lock()
VIDEO_QUERY_CACHE_TTL = 900
TIKTOK_API_CACHE = {}
TIKTOK_API_CACHE_TTL = 300
MUSIC_LINK_HOSTS = (
  "spotify.com", "spotify.link", "music.apple.com", "music.yandex.ru",
  "music.yandex.com", "music.yandex.by", "music.yandex.kz", "deezer.com",
  "tidal.com", "bandcamp.com", "soundcloud.com", "audius.co", "archive.org",
)
VIDEO_TITLE_FALLBACK_HOSTS = (
  "youtube.com", "youtu.be", "youtube-nocookie.com",
  "rutube.ru", "vimeo.com", "dailymotion.com", "vk.com", "tiktok.com"
)
def _host_in(url, domains):
  host = (urlparse(url).hostname or "").lower().rstrip(".")
  return bool(host) and any(host == d or host.endswith("." + d) for d in domains)
def extract_video_search_url(value):
  for candidate in VIDEO_SEARCH_URL_RE.findall(str(value or "")):
    candidate = candidate.rstrip(".,!?;:)]}>")
    if not candidate.lower().startswith(("http://", "https://")):
      candidate = "https://" + candidate.lstrip("/")
    try:
      parsed = urlparse(candidate)
      host = (parsed.hostname or "").lower().rstrip(".")
      if parsed.scheme not in ("http", "https") or not host:
        continue
      if any(host == domain or host.endswith("." + domain) for domain in VIDEO_SEARCH_HOSTS):
        return candidate
    except Exception:
      continue
  return ""
def extract_music_link(value):
  for candidate in VIDEO_SEARCH_URL_RE.findall(str(value or "")):
    candidate = candidate.rstrip(".,!?;:)]}>")
    if not candidate.lower().startswith(("http://", "https://")):
      candidate = "https://" + candidate.lstrip("/")
    if urlparse(candidate).scheme in ("http", "https") and _host_in(candidate, MUSIC_LINK_HOSTS):
      return candidate
  return ""
class _SupportedVideoRedirectHandler(urllib.request.HTTPRedirectHandler):
  def redirect_request(self, req, fp, code, msg, headers, newurl):
    target = urljoin(req.full_url, newurl)
    if not (extract_video_search_url(target) or extract_music_link(target)):
      raise urllib.error.HTTPError(
        req.full_url, code, "Перенаправление на неподдерживаемый адрес заблокировано", headers, fp
      )
    return super().redirect_request(req, fp, code, msg, headers, target)
def _expand_short_video_url(video_url):
  original = str(video_url or "").strip()
  try:
    parsed = urlparse(original)
    host = (parsed.hostname or "").lower().rstrip(".")
  except Exception:
    return original
  if host not in {"vt.tiktok.com", "vm.tiktok.com", "t.tiktok.com"}:
    return original
  request = urllib.request.Request(
    original,
    headers={
      "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
      "Referer": "https://www.tiktok.com/",
      "Range": "bytes=0-0",
    },
  )
  try:
    opener = urllib.request.build_opener(_SupportedVideoRedirectHandler())
    with opener.open(request, timeout=8) as response:
      final_url = response.geturl()
    if extract_video_search_url(final_url):
      print(f"TikTok short link expanded: {original} -> {final_url}")
      return final_url
  except Exception as e:
    print(f"Не удалось раскрыть короткую TikTok-ссылку {original}: {e!r}")
  return original
def _tiktok_api_video_data(video_url):
  expanded_url = _expand_short_video_url(video_url)
  candidates = list(dict.fromkeys((expanded_url, str(video_url or "").strip())))
  for candidate in candidates:
    if not candidate or not _host_in(candidate, ("tiktok.com",)):
      continue
    cache_key = candidate.split("?", 1)[0]
    now = time.time()
    with VIDEO_QUERY_CACHE_LOCK:
      cached = TIKTOK_API_CACHE.get(cache_key)
      if cached and now - cached[0] < TIKTOK_API_CACHE_TTL:
        return cached[1]
      if cached:
        TIKTOK_API_CACHE.pop(cache_key, None)
    try:
      request = urllib.request.Request(
        "https://www.tikwm.com/api/",
        data=urlencode({"url": candidate, "hd": "0"}).encode("utf-8"),
        headers={
          "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36",
          "Accept": "application/json, text/plain, */*",
          "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
          "Origin": "https://www.tikwm.com",
          "Referer": "https://www.tikwm.com/",
        },
        method="POST",
      )
      with urllib.request.urlopen(request, timeout=12) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
      if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Ответ TikWM превышает допустимый размер")
      payload = json.loads(raw.decode("utf-8", errors="replace"))
      if not isinstance(payload, dict) or str(payload.get("code")) != "0":
        message = payload.get("msg", "неизвестная ошибка") if isinstance(payload, dict) else "неверный JSON"
        raise RuntimeError(f"TikWM API: {message}")
      data = payload.get("data")
      if not isinstance(data, dict):
        raise RuntimeError("TikWM API не вернул данные видео")
      with VIDEO_QUERY_CACHE_LOCK:
        TIKTOK_API_CACHE[cache_key] = (time.time(), data)
        while len(TIKTOK_API_CACHE) > 100:
          oldest = min(TIKTOK_API_CACHE, key=lambda key: TIKTOK_API_CACHE[key][0])
          TIKTOK_API_CACHE.pop(oldest, None)
      return data
    except Exception as e:
      print(f"[TIKTOK API] Не удалось получить данные видео: {e!r}")
  return {}
def _tiktok_api_music_queries(video_url):
  data = _tiktok_api_video_data(video_url)
  music_info = data.get("music_info") if isinstance(data.get("music_info"), dict) else {}
  title = str(
    music_info.get("title")
    or data.get("music_title")
    or data.get("track")
    or ""
  ).strip()
  artist = str(
    music_info.get("author")
    or music_info.get("artist")
    or data.get("music_author")
    or ""
  ).strip()
  if not title or _is_generic_music_label(title):
    return []
  queries = []
  if artist and not _is_generic_music_label(artist):
    queries.append(f"{artist} - {title}")
  queries.append(title)
  return list(dict.fromkeys(q[:180] for q in queries if q))[:4]
def _download_tiktok_api_audio_sample(video_url, workdir):
  data = _tiktok_api_video_data(video_url)
  music_info = data.get("music_info") if isinstance(data.get("music_info"), dict) else {}
  audio_url = str(music_info.get("play") or data.get("music") or "").strip()
  if not audio_url:
    return None
  parsed = urlparse(audio_url)
  host = (parsed.hostname or "").lower().rstrip(".")
  allowed_cdn = (
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokcdn-eu.com",
    "tiktokcdn-eu.net",
  )
  if parsed.scheme != "https" or not any(host == d or host.endswith("." + d) for d in allowed_cdn):
    print("[TIKTOK API] Пропущена аудиоссылка с неподдерживаемого домена")
    return None
  try:
    request = urllib.request.Request(
      audio_url,
      headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36",
        "Referer": "https://www.tiktok.com/",
        "Accept": "audio/*, application/octet-stream;q=0.9, */*;q=0.8",
      },
    )
    with urllib.request.urlopen(request, timeout=15) as response:
      final = urlparse(response.geturl())
      final_host = (final.hostname or "").lower().rstrip(".")
      if final.scheme != "https" or not any(
        final_host == d or final_host.endswith("." + d) for d in allowed_cdn
      ):
        raise RuntimeError("Аудиоссылка перенаправлена на неподдерживаемый домен")
      raw = response.read(20 * 1024 * 1024 + 1)
    if len(raw) <= 1000 or len(raw) > 20 * 1024 * 1024:
      raise ValueError("Аудиофайл пустой или превышает лимит 20 МБ")
    extension = ".m4a" if final.path.lower().endswith(".m4a") else ".mp3"
    sample_path = os.path.join(workdir, "audio_sample_tiktok" + extension)
    with open(sample_path, "wb") as audio_file:
      audio_file.write(raw)
    return sample_path
  except Exception as e:
    print(f"[TIKTOK API] Не удалось получить аудиофрагмент для распознавания: {e!r}")
    return None
def _audd_result_query(payload):
  if not isinstance(payload, dict):
    return ""
  result = payload.get("result")
  if not isinstance(result, dict):
    return ""
  title = str(result.get("title") or result.get("track") or "").strip()
  artist = str(result.get("artist") or result.get("artist_name") or "").strip()
  if not title or _is_generic_music_label(title):
    return ""
  if artist and not _is_generic_music_label(artist):
    return f"{artist} - {title}"[:180]
  return title[:180]
def _split_audio_sample_for_recognition(sample_path, workdir):
  ffmpeg_path = shutil.which("ffmpeg")
  if not ffmpeg_path or not sample_path or not os.path.exists(sample_path):
    return [sample_path] if sample_path and os.path.exists(sample_path) else []
  samples = []
  for index, offset in enumerate((0, 9, 18), start=1):
    output_path = os.path.join(workdir, f"recognition_window_{index}.mp3")
    command = [ffmpeg_path, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-ss", str(offset), "-i", sample_path, "-t", "12", "-vn", "-ac", "1", "-ar", "44100", "-codec:a", "libmp3lame", "-q:a", "5", output_path]
    try:
      result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=False)
      if result.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 4000:
        samples.append(output_path)
    except Exception as e:
      print(f"Не удалось подготовить окно аудио для распознавания ({offset}s): {e!r}")
  return samples or [sample_path]
def _recognize_video_audio_query(video_url):
  api_token = os.environ.get("AUDD_API_TOKEN", "").strip()
  if not api_token:
    print("[AUDD] Не задан AUDD_API_TOKEN; аудиораспознавание пропущено")
    return ""
  expanded_url = _expand_short_video_url(video_url)
  workdir = tempfile.mkdtemp(prefix="video_music_recognition_")
  sample_path = None
  try:
    if _host_in(expanded_url, ("tiktok.com",)):
      sample_path = _download_tiktok_api_audio_sample(expanded_url, workdir)
      if sample_path:
        print("✅ TikTok: аудиодорожка получена через резервный API")
    if not sample_path:
      probe_options = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True, "socket_timeout": 12, "retries": 1, "extractor_retries": 1, "fragment_retries": 1, "playlistend": 1}
      print("🎵 Видео: получаю информацию для распознавания звука...")
      with yt_dlp.YoutubeDL(probe_options) as ydl:
        info = ydl.extract_info(expanded_url, download=False)
      if not isinstance(info, dict):
        return ""
      try:
        duration = float(info.get("duration") or 0)
      except (TypeError, ValueError):
        duration = 0
      if duration and duration < 5:
        print("Видео слишком короткое для надёжного распознавания музыки")
        return ""
      clip_end = min(32.0, duration) if duration else 30.0
      if clip_end < 5:
        return ""
      output_template = os.path.join(workdir, "audio_sample_%(id)s.%(ext)s")
      download_command = [sys.executable, "-m", "yt_dlp", "--format", "bestaudio/best", "--output", output_template, "--no-playlist", "--quiet", "--no-warnings", "--socket-timeout", "12", "--retries", "1", "--extractor-retries", "1", "--fragment-retries", "1", "--file-access-retries", "1", "--download-sections", f"*0-{clip_end:.1f}", "--no-part", expanded_url]
      print(f"🎵 Видео: загружаю аудиофрагмент до {int(clip_end)} секунд для распознавания...")
      try:
        download_result = subprocess.run(download_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=45, check=False)
      except subprocess.TimeoutExpired:
        print("⏱️ Загрузка аудиофрагмента остановлена — превышен лимит 45 секунд")
        return ""
      if download_result.returncode != 0:
        details = (download_result.stderr or download_result.stdout or "").strip()
        print(f"yt-dlp не смог скачать аудиофрагмент: {details[-1200:]}")
        return ""
      media_extensions = (".mp4", ".m4a", ".mp3", ".webm", ".mov", ".mkv", ".ogg", ".wav", ".opus", ".aac")
      media_files = []
      for filename in os.listdir(workdir):
        full_path = os.path.join(workdir, filename)
        if filename.startswith("audio_sample_") and filename.lower().endswith(media_extensions) and os.path.isfile(full_path) and os.path.getsize(full_path) > 1000:
          media_files.append(full_path)
      if not media_files:
        print("yt-dlp не сохранил аудиофрагмент")
        return ""
      sample_path = max(media_files, key=os.path.getsize)
    sample_paths = _split_audio_sample_for_recognition(sample_path, workdir)
    if not sample_paths:
      print("[AUDD] Не удалось подготовить аудио для распознавания")
      return ""
    # Standard AudD recognition processes a short excerpt. The first two
    # overlapping 12-second windows cover up to 21 seconds without excessive calls.
    candidate_samples = sample_paths[:2]
    print(f"🎵 [AUDD] Проверяю аудио ({len(candidate_samples)} фрагм.)...")
    for index, current_sample in enumerate(candidate_samples, start=1):
      try:
        sample_size = os.path.getsize(current_sample)
        if sample_size > 10 * 1024 * 1024:
          print(f"[AUDD] Фрагмент {index} больше лимита 10 МБ — пропускаю")
          continue
        content_type = mimetypes.guess_type(current_sample)[0] or "application/octet-stream"
        with open(current_sample, "rb") as audio_file:
          response = requests.post(
            "https://api.audd.io/",
            data={"api_token": api_token, "method": "recognize"},
            files={"file": (os.path.basename(current_sample), audio_file, content_type)},
            timeout=(5, 20),
          )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("status") != "success":
          error = payload.get("error", "неизвестная ошибка") if isinstance(payload, dict) else "неверный JSON"
          print(f"[AUDD] API вернул ошибку: {error}")
          continue
        recognized_query = _audd_result_query(payload)
        if recognized_query:
          print(f"[AUDD] Распознана композиция: {recognized_query}")
          return recognized_query
        print(f"[AUDD] Совпадение не найдено во фрагменте {index}")
      except requests.Timeout as e:
        print(f"[AUDD] Тайм-аут при распознавании фрагмента {index}: {e!r}")
      except requests.RequestException as e:
        print(f"[AUDD] Ошибка запроса для фрагмента {index}: {e!r}")
      except (ValueError, TypeError) as e:
        print(f"[AUDD] Некорректный ответ для фрагмента {index}: {e!r}")
      except Exception as e:
        print(f"[AUDD] Ошибка распознавания фрагмента {index}: {e!r}")
    print("[AUDD] Не удалось определить композицию ни в одном фрагменте")
    return ""
  except Exception as e:
    print(f"[AUDD] Не удалось обработать аудио видео: {e!r}")
    return ""
  finally:
    shutil.rmtree(workdir, ignore_errors=True)
def _is_generic_music_label(value):
  value = re.sub(r"\s+", " ", str(value or "")).strip().casefold()
  generic_labels = (
    "original sound", "original audio", "original audio recording", "original music",
    "promoted music", "unknown", "неизвестный звук", "неизвестная аудиозапись",
    "оригинальный звук", "исходный звук", "оригінальний звук",
    "оригінальний аудіозапис", "оригінальне аудіо", "оригінальна аудіодоріжка",
    "невідомий звук", "невідомий аудіозапис", "власний звук",
  )
  # TikTok may put the creator name before a generic localized sound label,
  # e.g. "Aerith - оригінальний аудіозапис". Check each side of separators.
  parts = re.split(r"\s*[-–—|]\s*", value)
  for part in parts:
    part = re.sub(r"\s+by\s+.*$", "", part).strip()
    if any(part == label or part.startswith(label + " ") for label in generic_labels):
      return True
  return False
def _walk_json_objects(root, max_nodes=12000):
  stack = [root]
  visited = 0
  while stack and visited < max_nodes:
    value = stack.pop()
    visited += 1
    if isinstance(value, dict):
      yield value
      stack.extend(v for v in value.values() if isinstance(v, (dict, list)))
    elif isinstance(value, list):
      stack.extend(v for v in value if isinstance(v, (dict, list)))
def _first_text_field(obj, names):
  if not isinstance(obj, dict):
    return ""
  for name in names:
    value = obj.get(name)
    if isinstance(value, str):
      value = " ".join(value.split()).strip()
      if value and len(value) <= 220:
        return value
    elif isinstance(value, dict):
      nested = _first_text_field(value, ("title", "name", "nickname", "unique_id"))
      if nested:
        return nested
  return ""
def _parse_embedded_json_blocks(page):
  parsed = []
  script_re = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)
  for match in script_re.finditer(page or ""):
    attrs = match.group(1) or ""
    body = (match.group(2) or "").strip()
    if not body:
      continue
    is_json = (
      "__UNIVERSAL_DATA_FOR_REHYDRATION__" in attrs
      or "SIGI_STATE" in attrs
      or "__NEXT_DATA__" in attrs
      or re.search(r"application/ld\+json", attrs, re.I)
    )
    if not is_json and not any(k in body for k in ("musicInfo", "musicName", "music_info")):
      continue
    if len(body) > 4 * 1024 * 1024:
      continue
    try:
      parsed.append(json.loads(unescape(body)))
    except Exception:
      start = body.find("{")
      end = body.rfind("}")
      if start >= 0 and end > start:
        try:
          parsed.append(json.loads(unescape(body[start:end + 1])))
        except Exception:
          pass
  return parsed
def _extract_tiktok_music_queries_from_object(root):
  queries = []
  seen = set()
  title_keys = (
    "musicName", "music_name", "musicTitle", "music_title", "trackName",
    "track_name", "songName", "song_name", "title"
  )
  artist_keys = ("authorName", "author_name", "artistName", "artist_name", "artist", "author")
  def add(title, artist=""):
    title = " ".join(str(title or "").split()).strip(" -–—|,.;:#")[:160]
    artist = " ".join(str(artist or "").split()).strip(" -–—|,.;:#")[:100]
    if not title or _is_generic_music_label(title):
      return
    query = f"{artist} - {title}" if artist and not _is_generic_music_label(artist) else title
    key = query.casefold()
    if key not in seen:
      seen.add(key)
      queries.append(query)
  for obj in _walk_json_objects(root):
    for music_key in ("music", "musicInfo", "music_info", "sound", "soundInfo"):
      music_obj = obj.get(music_key)
      if isinstance(music_obj, dict):
        title = _first_text_field(music_obj, title_keys)
        artist = _first_text_field(music_obj, artist_keys)
        add(title, artist)
    title = _first_text_field(
      obj,
      ("musicName", "music_name", "musicTitle", "music_title",
             "trackName", "track_name", "songName", "song_name")
    )
    artist = _first_text_field(obj, artist_keys)
    add(title, artist)
    if len(queries) >= 4:
      break
  return queries[:4]
def _video_oembed_payload(video_url):
  if _host_in(video_url, ("tiktok.com",)):
    endpoint = "https://www.tiktok.com/oembed?" + urlencode({"url": video_url})
  elif _host_in(video_url, ("youtube.com", "youtu.be", "youtube-nocookie.com")):
    endpoint = "https://www.youtube.com/oembed?" + urlencode({"url": video_url, "format": "json"})
  elif _host_in(video_url, ("vimeo.com",)):
    endpoint = "https://vimeo.com/api/oembed.json?" + urlencode({"url": video_url})
  else:
    return None
  try:
    payload = _http_json(endpoint, timeout=7)
    return payload if isinstance(payload, dict) else None
  except Exception as e:
    print(f"oEmbed не вернул метаданные для {video_url}: {e!r}")
    return None
def _video_page_music_metadata_queries(video_url):
  queries = []
  seen = set()
  def add(value):
    value = re.sub(r"https?://\S+", " ", unescape(str(value or "")))
    value = re.sub(r"#[\w\u0400-\u04ff]+", " ", value)
    value = " ".join(value.split()).strip(" -–—|,.;:#")[:180]
    if len(value) < 2 or _is_generic_music_label(value):
      return
    if value.casefold() not in seen:
      seen.add(value.casefold())
      queries.append(value)
  payload = _video_oembed_payload(video_url)
  if payload:
    title = payload.get("music_title") or payload.get("track") or payload.get("sound_title")
    artist = payload.get("music_author") or payload.get("artist")
    if title and artist:
      add(f"{artist} - {title}")
    elif title:
      add(title)
  try:
    page = _fetch_page_html(video_url, timeout=8, max_bytes=3 * 1024 * 1024)
  except Exception as e:
    print(f"Не удалось получить HTML страницы видео {video_url}: {e!r}")
    page = ""
  for data in _parse_embedded_json_blocks(page):
    for query in _extract_tiktok_music_queries_from_object(data):
      add(query)
      if len(queries) >= 4:
        return queries[:4]
  if page and not queries:
    for title_match in re.finditer(
      r'"(?:musicName|music_name|musicTitle|music_title|trackName)"\s*:\s*"((?:\\.|[^"\\]){2,180})"',
      page,
      re.I,
    ):
      raw_title = title_match.group(1)
      try:
        title = json.loads('"' + raw_title + '"')
      except Exception:
        title = raw_title.replace(r"\/", "/")
      add(title)
      if len(queries) >= 4:
        break
  return queries[:4]
def _extract_meta_content(page, key_names):
  wanted = {name.casefold() for name in key_names}
  for tag_match in re.finditer(r"<meta\b[^>]*>", page or "", re.I):
    tag = tag_match.group(0)
    attrs = {}
    for attr in re.finditer(r"([\w:-]+)\s*=\s*([\"'])(.*?)\2", tag, re.I | re.S):
      attrs[attr.group(1).casefold()] = unescape(attr.group(3))
    name = (attrs.get("property") or attrs.get("name") or "").casefold()
    if name in wanted and attrs.get("content"):
      return " ".join(attrs["content"].split()).strip()[:300]
  return ""
def _public_video_title_fallback(video_url):
  payload = _video_oembed_payload(video_url)
  title = str((payload or {}).get("title") or "").strip()
  author = str((payload or {}).get("author_name") or "").strip()
  try:
    page = _fetch_page_html(video_url, timeout=8, max_bytes=2 * 1024 * 1024)
  except Exception as e:
    print(f"Не удалось прочитать заголовок страницы {video_url}: {e!r}")
    page = ""
  if page:
    page_title = (_extract_meta_content(page, ("og:title", "twitter:title"))
                      or _extract_meta_content(page, ("title",)))
    if page_title:
      title = page_title
    if not title:
      title_tag = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
      if title_tag:
        title = unescape(re.sub(r"\s+", " ", title_tag.group(1))).strip()
  title = re.sub(r"\s*[|–—-]\s*(?:TikTok|YouTube|Vimeo|Facebook|Instagram).*$", "", title, flags=re.I)
  title = re.sub(r"(?i)^watch\s+", "", title)
  title = re.sub(r"(?i)\s+on\s+TikTok$", "", title)
  title = re.sub(r"#[\w\u0400-\u04ff]+", " ", title)
  title = " ".join(title.split()).strip(" -–—|")[:160]
  if not title or _is_generic_music_label(title):
    return ""
  if author and not _host_in(video_url, ("tiktok.com",)):
    return f"{author} - {title}"[:180]
  return title
def _video_url_metadata_queries(video_url):
  if not extract_video_search_url(video_url):
    raise ValueError("Ссылка не относится к поддерживаемому видеосервису.")
  expanded_url = _expand_short_video_url(video_url)
  cache_key = expanded_url or video_url
  now = time.time()
  with VIDEO_QUERY_CACHE_LOCK:
    cached = VIDEO_QUERY_CACHE.get(cache_key)
    if cached and now - cached[0] < VIDEO_QUERY_CACHE_TTL:
      cached_queries = cached[1]
      return list(cached_queries) if isinstance(cached_queries, (list, tuple)) else [cached_queries]
    if cached:
      VIDEO_QUERY_CACHE.pop(cache_key, None)
  if _host_in(expanded_url, ("tiktok.com",)):
    tikwm_queries = _tiktok_api_music_queries(expanded_url)
    if tikwm_queries:
      with VIDEO_QUERY_CACHE_LOCK:
        VIDEO_QUERY_CACHE[cache_key] = (time.time(), tuple(tikwm_queries))
        while len(VIDEO_QUERY_CACHE) > 200:
          oldest_key = min(VIDEO_QUERY_CACHE, key=lambda key: VIDEO_QUERY_CACHE[key][0])
          VIDEO_QUERY_CACHE.pop(oldest_key, None)
      print(f"[VIDEO SEARCH] TikTok: музыка получена через резервный API: {tikwm_queries}")
      return tikwm_queries
  options = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "noplaylist": True,
    "socket_timeout": 10,
    "retries": 0,
    "extractor_retries": 0,
    "fragment_retries": 0,
    "playlistend": 1,
    "ignoreerrors": False,
  }
  urls_to_try = [expanded_url]
  if video_url != expanded_url:
    urls_to_try.append(video_url)
  info = None
  last_error = None
  for candidate_url in urls_to_try:
    try:
      with yt_dlp.YoutubeDL(options) as ydl:
        candidate_info = ydl.extract_info(candidate_url, download=False)
      if isinstance(candidate_info, dict):
        info = candidate_info
        break
    except Exception as e:
      last_error = e
      print(f"Не удалось получить метаданные видео {candidate_url}: {e!r}")
  if not isinstance(info, dict):
    fallback_queries = _video_page_music_metadata_queries(expanded_url)
    if fallback_queries:
      with VIDEO_QUERY_CACHE_LOCK:
        VIDEO_QUERY_CACHE[cache_key] = (time.time(), tuple(fallback_queries))
        while len(VIDEO_QUERY_CACHE) > 200:
          oldest_key = min(VIDEO_QUERY_CACHE, key=lambda key: VIDEO_QUERY_CACHE[key][0])
          VIDEO_QUERY_CACHE.pop(oldest_key, None)
      print(f"Ссылка: музыка получена из публичных метаданных страницы: {fallback_queries}")
      return fallback_queries
    raise RuntimeError(
      "Не удалось получить название звука из видео. Источник мог закрыть метаданные или ограничить доступ."
    ) from last_error
  music_info = info.get("music_info") if isinstance(info.get("music_info"), dict) else {}
  track_name = (
    info.get("track")
    or info.get("music_title")
    or info.get("release_title")
    or music_info.get("title")
    or music_info.get("song")
  )
  track_name = str(track_name or "").strip()
  if _is_generic_music_label(track_name):
    track_name = ""
  artists = (
    info.get("artists")
    or music_info.get("artists")
    or music_info.get("authorName")
    or []
  )
  if isinstance(artists, str):
    artists = re.split(r"\s*(?:,|&| feat\.? | ft\.? )\s*", artists, flags=re.I)
  elif not isinstance(artists, (list, tuple)):
    artists = []
  clean_artists = [
    str(value).strip() for value in artists
    if value and not str(value).strip().lower().startswith("md5:")
  ]
  artist_name = ", ".join(clean_artists[:3])
  if not artist_name:
    artist_name = (
      info.get("artist")
      or info.get("artist_name")
      or music_info.get("artist")
      or music_info.get("author")
      or info.get("album_artist")
    )
  artist_name = str(artist_name or "").strip()
  description = str(info.get("description") or "")[:8000]
  queries = []
  def add_query(value):
    value = unescape(str(value or ""))
    value = re.sub(r"https?://\S+", " ", value)
    value = re.sub(r"#[\w\u0400-\u04ff]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip(" -–—|,.;:#")
    value = value[:180]
    if len(value) < 2 or _is_generic_music_label(value):
      return
    if value.casefold() not in {item.casefold() for item in queries}:
      queries.append(value)
  if track_name and artist_name:
    add_query(f"{artist_name} - {track_name}")
  if track_name:
    add_query(track_name)
  for line in description.splitlines():
    match = re.search(
      r"(?i)(?:song|track|music|audio|sound|песня|трек|музыка)"
      r"\s*[:：—-]\s*(.{3,160})",
      line,
    )
    if match:
      add_query(match.group(1))
      if len(queries) >= 4:
        break
  if len(queries) < 4:
    try:
      for fallback_query in _video_page_music_metadata_queries(expanded_url):
        add_query(fallback_query)
        if len(queries) >= 4:
          break
    except Exception as e:
      print(f"Резервное чтение музыкальных метаданных страницы не удалось: {e!r}")
  if not queries:
    raise RuntimeError(
      "В видео не нашлось названия композиции. Попробуй отправить другую ссылку "
      "или несколько слов из песни."
    )
  queries = queries[:4]
  with VIDEO_QUERY_CACHE_LOCK:
    VIDEO_QUERY_CACHE[cache_key] = (time.time(), tuple(queries))
    while len(VIDEO_QUERY_CACHE) > 200:
      oldest_key = min(VIDEO_QUERY_CACHE, key=lambda key: VIDEO_QUERY_CACHE[key][0])
      VIDEO_QUERY_CACHE.pop(oldest_key, None)
  print(f"Ссылка на видео: варианты поиска музыки: {queries}")
  return queries
def _video_url_metadata_query(video_url):
  queries = _video_url_metadata_queries(video_url)
  return queries[0] if queries else ""
def _video_title_fallback_query(video_url):
  if not _host_in(video_url, VIDEO_TITLE_FALLBACK_HOSTS):
    return ""
  title = ""
  if not _host_in(video_url, ("tiktok.com",)):
    try:
      opts = {
        "quiet": True, "no_warnings": True, "skip_download": True,
        "noplaylist": True, "socket_timeout": 10, "retries": 0,
        "extractor_retries": 0, "fragment_retries": 0,
      }
      with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(_expand_short_video_url(video_url), download=False) or {}
      title = str(info.get("title") or "")
    except Exception as e:
      print(f"Не удалось получить название видео через yt-dlp: {e!r}")
  if not title:
    title = _public_video_title_fallback(video_url)
  title = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", title)
  title = re.sub(
    r"(?i)\b(official|music|video|audio|lyrics?|clip|клип|премьера|hd|4k)\b",
    " ", title
  )
  title = re.sub(r"#[\w\u0400-\u04ff]+", " ", title)
  title = " ".join(title.split()).strip(" -–—|")[:160]
  if _is_generic_music_label(title):
    return ""
  return title
def _fetch_page_html(url, timeout=10, max_bytes=1024 * 1024):
  request = urllib.request.Request(url, headers={
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.8,ru;q=0.6",
  })
  opener = urllib.request.build_opener(_SupportedVideoRedirectHandler())
  with opener.open(request, timeout=timeout) as response:
    raw = response.read(max_bytes)
    charset = response.headers.get_content_charset() or "utf-8"
  return raw.decode(charset, errors="replace")
def _page_title_query(url):
  page = _fetch_page_html(url)
  og = (re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', page, re.I)
          or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']', page, re.I))
  og_title = unescape(og.group(1)).strip() if og else ""
  t = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
  page_title = unescape(re.sub(r"\s+", " ", t.group(1))).strip() if t else ""
  service_tail = r"(?:Spotify|Apple Music|Deezer|TIDAL|Bandcamp|Яндекс)"
  for source in (page_title, og_title):
    if not source:
      continue
    m = re.match(
      r"^(?P<t>.+?)\s*[-–—]\s*(?:song|single|ep)?(?:\s+and lyrics)?\s*by\s+(?P<a>.+?)\s*(?:[|\-–—].*)?$",
      source, re.I)
    if not m:
      m = re.match(r"^(?P<t>.+?)\s+by\s+(?P<a>.+?)\s*[|\-–—]\s*" + service_tail + r".*$", source, re.I)
    if m:
      artist = re.sub(r"\s+on\s+" + service_tail + r".*$", "", m.group("a"), flags=re.I).strip()
      return f"{artist} - {m.group('t').strip()}"[:160]
  value = og_title or page_title
  value = re.sub(r"\s*[|\-–—]\s*" + service_tail + r".*$", "", value, flags=re.I)
  value = re.sub(r"\s*[-–—]\s*(слушать|на Яндекс).*$", "", value, flags=re.I)
  return re.sub(r"\s+", " ", value).strip(" -–—|")[:160]
def _direct_track_from_link(url):
  host = (urlparse(url).hostname or "").lower()
  if host == "soundcloud.com" or host.endswith(".soundcloud.com"):
    info = resolve_soundcloud_metadata(url)
    if not info or info.get("entries"):
      return None
    return normalize_miniapp_track({
      "url": info.get("webpage_url") or url,
      "title": info.get("title"),
      "uploader": info.get("uploader") or info.get("artist"),
      "thumbnail": best_soundcloud_thumbnail(info),
      "duration": info.get("duration"),
      "source": "soundcloud",
    })
  if host == "audius.co" or host.endswith(".audius.co"):
    raw = _audius_data_track(audius_api_json("/resolve", {"url": url}))
    cand = audius_candidate(raw) if raw else None
    return normalize_miniapp_track(cand) if cand else None
  if host in ("archive.org", "www.archive.org"):
    parts = [p for p in urlparse(url).path.split("/") if p]
    if len(parts) >= 2 and parts[0] == "details":
      cand = internet_archive_candidate(parts[1], internet_archive_metadata(parts[1]))
      return normalize_miniapp_track(cand) if cand else None
  return None
def _music_link_oembed_query(url):
  host = (urlparse(url).hostname or "").lower()
  if host == "spotify.link" or host.endswith(".spotify.link") or host == "open.spotify.com":
    payload = _http_json(
      "https://open.spotify.com/oembed?" + urlencode({"url": url}), timeout=7
    )
    if isinstance(payload, dict):
      title = str(payload.get("title") or "").strip()
      if title and not _is_generic_music_label(title):
        return title[:160]
  return ""
def _search_by_music_link(url, count):
  results = []
  title_query = ""
  try:
    direct = _direct_track_from_link(url)
  except Exception as e:
    print(f"Прямая ссылка на трек не открылась: {e!r}")
    direct = None
  if direct:
    results.append(direct)
    title_query = f"{direct.get('uploader', '')} {direct['title']}".strip()
  else:
    try:
      title_query = _page_title_query(url)
    except Exception as e:
      print(f"Не удалось прочитать страницу {url}: {e!r}")
    if not title_query:
      try:
        title_query = _music_link_oembed_query(url)
      except Exception as e:
        print(f"Не удалось получить oEmbed музыкальной ссылки: {e!r}")
  if title_query:
    try:
      results += cached_soundcloud_search(title_query, count, "track")
    except Exception as e:
      print(f"Поиск по данным ссылки не удался: {e!r}")
  return dedupe_tracks(results)[:count]
def _fetch_lyricscom_html(url, timeout=10, max_bytes=2 * 1024 * 1024):
  request = urllib.request.Request(
    url,
    headers={
      "User-Agent": "Mozilla/5.0 (compatible; DevMusicSearch/1.0)",
      "Accept": "text/html,application/xhtml+xml",
    }
  )
  with urllib.request.urlopen(request, timeout=timeout) as response:
    raw = response.read(max_bytes + 1)
    if len(raw) > max_bytes:
      raise ValueError("Страница текстов песен слишком большая")
    charset = response.headers.get_content_charset() or "utf-8"
  return raw.decode(charset, errors="replace")
def _lyricscom_song_page_contains_phrase(song_url, phrase):
  try:
    page = _fetch_lyricscom_html(song_url, timeout=6, max_bytes=1024 * 1024)
    match = re.search(
      r"<(?:pre|div)\b[^>]*id=[\"']lyric-body-text[\"'][^>]*>(.*?)</(?:pre|div)>",
      page,
      re.I | re.S
    )
    if not match:
      return False
    lyrics_text = re.sub(r"<[^>]+>", " ", match.group(1))
    lyrics_text = unescape(re.sub(r"\s+", " ", lyrics_text))
    return norm_text(phrase) in norm_text(lyrics_text)
  except Exception as e:
    print(f"Не удалось проверить совпадение в тексте песни: {e!r}")
    return False
def search_song_titles_by_lyric_fragment(phrase, limit=4):
  phrase = " ".join(str(phrase or "").split()).strip()[:160]
  if len(phrase) < 8 or len(phrase.split()) < 3:
    return []
  search_url = "https://www.lyrics.com/serp.php?" + urlencode({
    "st": phrase,
    "qtype": "2",
  })
  try:
    page = _fetch_lyricscom_html(search_url, timeout=8, max_bytes=3 * 1024 * 1024)
  except Exception as e:
    print(f"Поиск фразы в Lyrics.com временно недоступен: {e!r}")
    return []
  link_pattern = re.compile(
    r"<a\b[^>]*href=[\"'](?P<href>[^\"']*/lyric/\d+[^\"']*)[\"'][^>]*>"
    r"(?P<title>.*?)</a>",
    re.I | re.S
  )
  matches = []
  seen_urls = set()
  for item in link_pattern.finditer(page):
    href = unescape(item.group("href"))
    song_url = urljoin("https://www.lyrics.com", href)
    title = re.sub(r"<[^>]+>", " ", item.group("title"))
    title = re.sub(r"\s+", " ", unescape(title)).strip(" -–—|")
    if not title or len(title) < 2:
      continue
    if song_url in seen_urls:
      continue
    seen_urls.add(song_url)
    matches.append((title[:160], song_url))
    if len(matches) >= 5:
      break
  if not matches:
    return []
  with ThreadPoolExecutor(max_workers=len(matches)) as pool:
    checks = list(pool.map(lambda m: _lyricscom_song_page_contains_phrase(m[1], phrase), matches))
  found_titles = [m[0] for m, ok in zip(matches, checks) if ok]
  return list(dict.fromkeys(found_titles))[:max(1, min(8, int(limit)))]
def _video_track_matches_query(track, query):
  tokens = [t for t in _query_tokens(query) if t not in GENERIC_SEARCH_TOKENS]
  if not tokens:
    return False
  title_words = set(norm_text(track.get("title")).split())
  artist_words = set(norm_text(track.get("uploader")).split())
  all_words = title_words | artist_words
  if len(tokens) == 1:
    return tokens[0] in all_words
  return _track_matches_track_query(track, query)
def _search_video_query_variants(queries, count):
  found = []
  errors = []
  unique_queries = []
  for value in queries or []:
    value = " ".join(str(value or "").split()).strip()
    if value and value.casefold() not in {q.casefold() for q in unique_queries}:
      unique_queries.append(value)
  if not unique_queries:
    return [], []
  with ThreadPoolExecutor(max_workers=min(4, len(unique_queries))) as pool:
    futures = {pool.submit(cached_soundcloud_search, q, count, "track"): q for q in unique_queries}
    for future in as_completed(futures):
      q = futures[future]
      try:
        for track in future.result() or []:
          found.append((q, track))
      except Exception as e:
        errors.append(e)
        print(f"Поиск по данным ссылки «{q}» не удался: {e!r}")
  verified = []
  seen = set()
  for q, track in found:
    if not _video_track_matches_query(track, q):
      continue
    url = str(track.get("url") or "")
    key = url or (norm_text(track.get("title")), norm_text(track.get("uploader")))
    if key in seen:
      continue
    seen.add(key)
    verified.append(track)
  ranked = dedupe_ranked_titles(score_tracks(verified, unique_queries))
  return [track for _, track in ranked[:count]], errors
def unified_music_search(query, count=30):
  query = " ".join(str(query or "").split()).strip()
  count = max(1, min(100, int(count)))
  if not query:
    return []
  music_link = extract_music_link(query)
  if music_link:
    return _search_by_music_link(music_link, count)
  video_url = extract_video_search_url(query)
  if video_url:
    host = (urlparse(video_url).hostname or "").lower()
    is_tiktok = _host_in(video_url, ("tiktok.com",))
    print(f"[VIDEO SEARCH] Начинаю разбор ссылки: host={host}, url={video_url}")
    song_queries = []
    metadata_error = None
    recognized_query = ""
    audio_recognition_attempted = False
    if is_tiktok:
      audio_recognition_attempted = True
      recognized_query = _recognize_video_audio_query(video_url)
      if recognized_query:
        print(f"[VIDEO SEARCH] AudD распознал TikTok: {recognized_query}")
        recognized_tracks, recognized_errors = _search_video_query_variants([recognized_query], count)
        if recognized_tracks:
          print(
            "[VIDEO SEARCH] Подтверждённые совпадения AudD: "
            + "; ".join(
              f"{t.get('title', '')} — {t.get('uploader', '')} [{t.get('source', 'unknown')}]"
              for t in recognized_tracks[:5]
            )
          )
          return recognized_tracks[:count]
        if recognized_errors:
          print(f"[VIDEO SEARCH] Поиск трека AudD не удался: {recognized_errors[0]!r}")
    try:
      song_queries = _video_url_metadata_queries(video_url)
    except Exception as e:
      metadata_error = e
      print(f"[VIDEO SEARCH] Не удалось получить музыкальные метаданные: {e!r}")
    if song_queries:
      print(f"[VIDEO SEARCH] Найдены метаданные звука: {song_queries}")
      verified_tracks, search_errors = _search_video_query_variants(song_queries, count)
      if verified_tracks:
        print(
          "[VIDEO SEARCH] Подтверждённые совпадения: "
          + "; ".join(
            f"{t.get('title', '')} — {t.get('uploader', '')} [{t.get('source', 'unknown')}]"
            for t in verified_tracks[:5]
          )
        )
        return verified_tracks[:count]
      if search_errors:
        print(f"[VIDEO SEARCH] Поиск по метаданным завершился с ошибкой: {search_errors[0]!r}")
    if not audio_recognition_attempted:
      audio_recognition_attempted = True
      recognized_query = _recognize_video_audio_query(video_url)
      if recognized_query:
        print(f"[VIDEO SEARCH] AudD распознал композицию: {recognized_query}")
        recognized_tracks, recognized_errors = _search_video_query_variants([recognized_query], count)
        if recognized_tracks:
          print(
            "[VIDEO SEARCH] Найдены совпадения AudD: "
            + "; ".join(
              f"{t.get('title', '')} — {t.get('uploader', '')} [{t.get('source', 'unknown')}]"
              for t in recognized_tracks[:5]
            )
          )
          return recognized_tracks[:count]
        if recognized_errors:
          print(f"[VIDEO SEARCH] Поиск распознанного трека не удался: {recognized_errors[0]!r}")
    if not is_tiktok and _host_in(video_url, VIDEO_TITLE_FALLBACK_HOSTS):
      title_query = _video_title_fallback_query(video_url)
      if title_query:
        print(f"[VIDEO SEARCH] Запасной запрос по заголовку видео: {title_query}")
        title_tracks, title_errors = _search_video_query_variants([title_query], count)
        if title_tracks:
          return title_tracks[:count]
        if title_errors:
          print(f"[VIDEO SEARCH] Поиск по заголовку видео не удался: {title_errors[0]!r}")
    if metadata_error:
      print(f"[VIDEO SEARCH] Не удалось распознать ссылку {video_url}: {metadata_error!r}")
    print(f"[VIDEO SEARCH] Надёжное совпадение не найдено для ссылки: {video_url}")
    return []
  title_tracks = cached_soundcloud_search(query, count, "track")
  words = query.split()
  lyric_titles = []
  if len(query) >= 12 and len(words) >= 3:
    lyric_titles = search_song_titles_by_lyric_fragment(query, limit=4)
  if not lyric_titles:
    return title_tracks[:count]
  lyric_tracks = []
  with ThreadPoolExecutor(max_workers=min(3, len(lyric_titles))) as pool:
    jobs = [
      pool.submit(cached_soundcloud_search, song_title, 15, "track")
      for song_title in lyric_titles
    ]
    for future in as_completed(jobs):
      try:
        lyric_tracks.extend(future.result() or [])
      except Exception as e:
        print(f"Не удалось найти аудио по найденному названию песни: {e!r}")
  lyric_ranked = score_tracks(dedupe_tracks(lyric_tracks), lyric_titles)
  lyric_ranked = dedupe_ranked_titles(lyric_ranked)
  lyric_tracks_sorted = [track for _, track in lyric_ranked]
  return dedupe_tracks(lyric_tracks_sorted + title_tracks)[:count]
def cached_unified_music_search(query, count=30):
  normalized_query = norm_text(query) or str(query or "").strip().casefold()
  if extract_music_link(query) or extract_video_search_url(query):
    normalized_query = str(query).strip()
  count = max(1, min(100, int(count)))
  cache_key = (normalized_query, count, "unified")
  now = time.time()
  with search_cache_lock:
    cached = search_results_cache.get(cache_key)
    if cached and now - cached[0] < SEARCH_CACHE_TTL:
      return cached[1]
    if cached:
      search_results_cache.pop(cache_key, None)
  tracks = unified_music_search(query, count)
  if tracks:
    with search_cache_lock:
      search_results_cache[cache_key] = (time.time(), tracks)
      while len(search_results_cache) > 100:
        oldest_key = min(search_results_cache, key=lambda key: search_results_cache[key][0])
        search_results_cache.pop(oldest_key, None)
  return tracks
def store_tracks(tracks):
  sid = os.urandom(4).hex()
  with tracks_cache_lock:
    tracks_cache[sid] = tracks
    while len(tracks_cache) > 300:
      tracks_cache.pop(next(iter(tracks_cache)))
  return sid
def qid(query, base=None):
  base = base or query
  key = hashlib.md5(f"{query}\n{base}".encode("utf-8")).hexdigest()[:10]
  with query_store_lock:
    query_store[key] = (query, base)
    while len(query_store) > 3000:
      query_store.pop(next(iter(query_store)))
  return key
def get_query(key):
  with query_store_lock:
    return query_store.get(key)
@bot.inline_handler(func=lambda query: True)
def inline_query(query):
  search_text = query.query.strip()
  if not search_text:
    return
  def worker():
    try:
      tracks = cached_unified_music_search(search_text, 20)[:10]
      inline_tracks_cache[query.from_user.id] = tracks
      trim_dict(inline_tracks_cache, 500)
      results = []
      for i, track in enumerate(tracks):
        kb = InlineKeyboardMarkup()
        kb.add(InlineKeyboardButton("⏳ Загрузка...", callback_data="ignore"))
        results.append(
          telebot.types.InlineQueryResultArticle(
            id=str(i),
            title=track["title"][:50],
            description=f"Автор: {track['uploader']} | Нажми для отправки",
            input_message_content=telebot.types.InputTextMessageContent(
              message_text=f"⏳ Загружаю трек: {track['title'][:40]}..."
            ),
            reply_markup=kb
          )
        )
      bot.answer_inline_query(query.id, results, cache_time=1)
    except Exception as e:
      print(f"Ошибка инлайн-поиска: {e}")
  threading.Thread(target=worker, daemon=True).start()
@bot.chosen_inline_handler(func=lambda chosen: True)
def handle_chosen_inline(chosen):
  user_id = chosen.from_user.id
  register_user(user_id)
  def worker():
    try:
      result_id = int(chosen.result_id)
    except ValueError:
      return
    user_tracks = inline_tracks_cache.get(user_id, [])
    if result_id >= len(user_tracks):
      return
    track = user_tracks[result_id]
    track_url = track["url"]
    title = track["title"]
    uploader = track["uploader"]
    inline_msg_id = chosen.inline_message_id
    if not inline_msg_id:
      print("chosen_inline_result без inline_message_id — проверь, что у результата есть reply_markup")
      return
    cached = audio_cache.get(track_url)
    if cached and not str(cached).startswith("http"):
      try:
        bot.edit_message_media(
          media=InputMediaAudio(media=cached, title=title, performer=uploader),
          inline_message_id=inline_msg_id
        )
        count_download()
        return
      except Exception as e:
        print(f"Ошибка отправки из кэша (инлайн): {e}")
    workdir = tempfile.mkdtemp(prefix="inl_")
    try:
      with download_slots:
        delivered_track, info, audio_filename, thumbnail_filename = prepare_track_with_alternates(
          track, workdir, fallback_tracks=user_tracks
        )
      with open(audio_filename, "rb") as audio:
        thumb_file = open(thumbnail_filename, "rb") if thumbnail_filename and os.path.exists(thumbnail_filename) else None
        try:
          backup_msg = bot.send_audio(
            chat_id=BACKUP_CHANNEL_ID,
            audio=audio,
            title=info.get('title', title),
            performer=info.get('uploader', uploader),
            thumbnail=thumb_file,
            caption=audius_attribution_caption(info)
          )
        finally:
          if thumb_file:
            thumb_file.close()
      file_id = backup_msg.audio.file_id
      cache_audio(delivered_track.get("url") or track_url, file_id)
      bot.edit_message_media(
        media=InputMediaAudio(
          media=file_id,
          title=info.get('title', title),
          performer=info.get('uploader', uploader)
        ),
        inline_message_id=inline_msg_id
      )
      count_download()
    except Exception as e:
      report_error(f"Ошибка скачивания (инлайн) {track_url}", e)
      try:
        bot.edit_message_text("❌ Не удалось скачать трек.", inline_message_id=inline_msg_id)
      except Exception:
        pass
    finally:
      shutil.rmtree(workdir, ignore_errors=True)
  threading.Thread(target=worker, daemon=True).start()
@bot.message_handler(commands=['stats'])
def stats_command(message):
  chat_id = message.chat.id
  register_user(chat_id)
  start_ping = time.time()
  bot.get_me()
  ping_ms = int((time.time() - start_ping) * 1000)
  now = time.time()
  month_ago = now - (28 * 24 * 60 * 60)
  real_users_count = sum(1 for uid, last_seen in list(active_users.items()) if last_seen >= month_ago)
  recent_users_count = max(0, real_users_count + users_offset)
  uptime_seconds = int(time.time() - bot_start_time)
  hours = uptime_seconds // 3600
  minutes = (uptime_seconds % 3600) // 60
  stats_text = (
    f"📊 **Статистика бота:**\n\n"
    f"👥 Активных пользователей: `{recent_users_count}`\n"
    f"⏱ Время работы: `{hours}ч {minutes}м`\n"
    f"📥 Скачано треков: `{stats_data.get('total_downloads', 0)}`\n"
    f"⚡️ Пинг сервера: `{ping_ms} мс`\n\n"
    f"🟢 Статус: `Онлайн (Render)`"
  )
  bot.reply_to(message, stats_text, parse_mode="Markdown")
@bot.message_handler(commands=['donate'])
def donate_command(message):
  chat_id = message.chat.id
  register_user(chat_id)
  markup = InlineKeyboardMarkup(row_width=2)
  markup.add(
    InlineKeyboardButton(text="⭐ 5 звёзд", callback_data="donate_5"),
    InlineKeyboardButton(text="⭐ 10 звёзд", callback_data="donate_10"),
    InlineKeyboardButton(text="👑 VIP Неделя (50⭐)", callback_data="buy_vip_7"),
    InlineKeyboardButton(text="👑 VIP Месяц (150⭐)", callback_data="buy_vip_30"),
    InlineKeyboardButton(text="✍️ Своё количество", callback_data="donate_custom")
  )
  bot.send_message(
    chat_id,
    "💖 Спасибо за желание поддержать проект!\nВыбери сумму в звёздах или купи VIP статус:",
    reply_markup=markup
  )
@bot.callback_query_handler(func=lambda call: call.data.startswith(("donate_", "buy_vip_")))
def handle_donate_callback(call):
  chat_id = call.message.chat.id
  action = call.data
  if action == "donate_custom":
    waiting_for_custom_stars.add(chat_id)
    bot.answer_callback_query(call.id)
    bot.send_message(chat_id, "✍️ Напиши число — сколько звёзд отправить (например: `50`):", parse_mode="Markdown")
    return
  if action.startswith("buy_vip_"):
    try:
      days = int(action.replace("buy_vip_", ""))
    except ValueError:
      return bot.answer_callback_query(call.id)
    plan = VIP_PLANS.get(days)
    if not plan:
      return bot.answer_callback_query(call.id, "Тариф не найден.")
    send_invoice_stars(chat_id, plan["stars"], plan["title"], f"vip_{days}")
  else:
    try:
      stars_count = int(action.replace("donate_", ""))
    except ValueError:
      return bot.answer_callback_query(call.id)
    send_invoice_stars(chat_id, stars_count, "Поддержка проекта", "donate")
  bot.answer_callback_query(call.id)
def send_invoice_stars(chat_id, amount, title="Поддержка проекта", payload="donate", description=None):
  prices = [LabeledPrice(label=title, amount=amount)]
  bot.send_invoice(
    chat_id=chat_id,
    title=title,
    description=description or f'Сумма: {amount} ⭐',
    invoice_payload=payload,
    provider_token='',
    currency='XTR',
    prices=prices,
    start_parameter='vip'
  )
@bot.pre_checkout_query_handler(func=lambda query: True)
def checkout(pre_checkout_query):
  bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)
@bot.message_handler(content_types=['successful_payment'])
def got_payment(message):
  payload = message.successful_payment.invoice_payload
  user_id = message.from_user.id
  if payload.startswith("gift_"):
    # gift_<days>_<recipient_id>_<payer_id>
    parts = payload.split("_")
    if len(parts) != 4:
      report_error("Некорректный payload подарочного VIP", payload)
      return
    try:
      gift_days = int(parts[1])
      recipient_id = int(parts[2])
      payer_id = int(parts[3])
    except ValueError:
      report_error("Некорректный payload подарочного VIP", payload)
      return
    if gift_days not in VIP_PLANS or recipient_id <= 0:
      report_error("Неизвестный тариф подарочного VIP", payload)
      return
    if payer_id != user_id:
      report_error("Плательщик подарочного VIP не совпадает с payload", payload)
      return
    set_vip_status(recipient_id, duration_days=gift_days)
    bot.reply_to(
      message,
      f"🎁 Готово! Ты подарил VIP на {gift_days} дн. пользователю `{recipient_id}`.\n"
      f"Теперь у него статус: {format_vip_status(recipient_id)}",
      parse_mode="Markdown",
    )
    try:
      bot.send_message(
        recipient_id,
        f"🎁 Тебе подарили VIP на {gift_days} дн.! 👑\n\n"
        f"{format_vip_status(recipient_id)}\n\n"
        "Открой приложение: /app — темы, эффекты и лимит 50 треков уже доступны.",
      )
    except Exception as e:
      print(f"Не удалось уведомить получателя подарка {recipient_id}: {e!r}")
    try:
      bot.send_message(ADMIN_ID, f"🎁 Подарочный VIP: {payer_id} -> {recipient_id}, {gift_days} дн., {message.successful_payment.total_amount} ⭐")
    except Exception:
      pass
  elif payload.startswith("vip_"):
    try:
      days = int(payload.replace("vip_", ""))
    except ValueError:
      return
    if days not in VIP_PLANS:
      return
    set_vip_status(user_id, duration_days=days)
    bot.reply_to(message, f"🎉 Поздравляем! VIP выдан на {days} дн.\n{format_vip_status(user_id)}\n\nВсе функции разблокированы ❤️")
    try:
      bot.send_message(ADMIN_ID, f"💰 Покупка VIP: user {user_id}, {days} дн., {message.successful_payment.total_amount} ⭐")
    except Exception:
      pass
  else:
    bot.reply_to(message, "🎉 Ура! Огромное спасибо за донат! Твоя поддержка бесценна ❤️")
@bot.message_handler(commands=['m', 'play', 'music'])
def handle_group_music(message):
  chat_id = message.chat.id
  register_user(chat_id)
  args = message.text.split(maxsplit=1)
  if len(args) < 2:
    bot.reply_to(message, "❗️ Напиши название трека после команды.\nПример: `/m terranova`", parse_mode="Markdown")
    return
  search_music_by_query(message, query=args[1], user_id=message.from_user.id, page=1, is_new=True)
@bot.message_handler(commands=['author', 'artist', 'a'])
def handle_author_music(message):
  chat_id = message.chat.id
  if not check_user_subscription(message.from_user.id):
    send_subscription_prompt(chat_id)
    return
  register_user(chat_id)
  args = message.text.split(maxsplit=1)
  if len(args) < 2:
    bot.reply_to(message, "❗️ Напиши имя исполнителя после команды.\nПример: `/author Miyagi`", parse_mode="Markdown")
    return
  search_music_by_query(message, query=args[1], user_id=message.from_user.id, page=1, is_new=True)
@bot.message_handler(commands=['discover', 'genres', 'd'])
def handle_discover(message):
  chat_id = message.chat.id
  if not check_user_subscription(message.from_user.id):
    send_subscription_prompt(chat_id)
    return
  register_user(chat_id)
  text = (
    "🧭 **Не знаешь, что послушать? Выбирай направление:**\n\n"
    "• **Поп:** Мелодичные песни с простым ритмом.\n"
    "• **Рок:** Энергичный стиль с электрогитарами.\n"
    "• **Хип-хоп:** Ритмичный речитатив под бит.\n"
    "• **Джаз:** Импровизационные композиции.\n"
    "• **Phonk:** Агрессивный бас и качающий ритм.\n"
    "• **TikTok Hits:** Треки из коротких видео.\n\n"
    "👇 *Нажми на кнопку ниже, и я подберу музыку!*"
  )
  markup = InlineKeyboardMarkup(row_width=2)
  markup.add(
    InlineKeyboardButton(text="🕺 Поп", callback_data="genre_Pop hits"),
    InlineKeyboardButton(text="🎸 Рок", callback_data="genre_Rock hits"),
    InlineKeyboardButton(text="🎤 Хип-хоп", callback_data="genre_Rap Hip-Hop"),
    InlineKeyboardButton(text="🎷 Джаз", callback_data="genre_Jazz"),
    InlineKeyboardButton(text="🏎 Phonk", callback_data="genre_Phonk"),
    InlineKeyboardButton(text="📱 TikTok Hits", callback_data="genre_TikTok viral music")
  )
  bot.send_message(chat_id, text, parse_mode="Markdown", reply_markup=markup)
RANDOM_MODIFIERS = ["mix", "2024", "2025", "2026", "playlist", "hits", "top", "remix", "vibes",
          "chill", "night", "club", "party", "bass", "popular", "edit"]
FILTER_QUERY = {"speedup": "sped up", "slowed": "slowed reverb"}
def random_query(base):
  return f"{base} {random.choice(RANDOM_MODIFIERS)} {random.choice(RANDOM_MODIFIERS)}".strip()
@bot.callback_query_handler(func=lambda call: call.data.startswith("genre_"))
def handle_genre_selection(call):
  chat_id = call.message.chat.id
  if not check_user_subscription(call.from_user.id):
    bot.answer_callback_query(call.id, "❌ Сначала подпишись на группу", show_alert=True)
    send_subscription_prompt(chat_id)
    return
  register_user(chat_id)
  genre_base = call.data.replace("genre_", "")
  bot.answer_callback_query(call.id, "🎲 Собираю случайные треки...")
  search_music_by_query(
    call.message, query=random_query(genre_base), user_id=call.from_user.id,
    page=1, is_new=True, is_random=True, base_query=genre_base
  )
@bot.message_handler(func=lambda message: message.chat.type == 'private' and bool(message.text) and not message.text.startswith('/'))
def text_handler(message):
  chat_id = message.chat.id
  register_user(chat_id)
  if message.from_user.id in waiting_for_gift_recipient:
    pending = waiting_for_gift_recipient.get(message.from_user.id) or {}
    recipient_id = pending.get("recipient_id") or _gift_recipient_from_message(message)
    recipient_id, error = _validate_gift_recipient(message.from_user.id, recipient_id) if recipient_id else (None, "❌ Не понял, кому дарить. Отправь числовой Telegram ID, `@username`, перешли его сообщение или ответь на него.")
    if error:
      bot.reply_to(message, error)
      return
    days = pending.get("days") or 30
    waiting_for_gift_recipient.pop(message.from_user.id, None)
    _send_gift_invoice(chat_id, message.from_user.id, recipient_id, int(days))
    return
  if chat_id in waiting_for_custom_stars:
    waiting_for_custom_stars.discard(chat_id)
    text = message.text.strip()
    if text.isdigit() and 0 < int(text) <= 10000:
      send_invoice_stars(chat_id, int(text), "Поддержка проекта", "donate")
    else:
      bot.reply_to(message, "❌ Пожалуйста, введи корректное число. Попробуй снова через /donate")
    return
  if not check_user_subscription(message.from_user.id):
    send_subscription_prompt(chat_id)
    return
  search_music_by_query(message, query=message.text, user_id=message.from_user.id, page=1, is_new=True)
PAGED_FETCH_COUNT = 60
def search_music_by_query(message, query, user_id, page=1, is_new=False, is_filter=False,
                          is_random=False, base_query=None):
  chat_id = message.chat.id
  base_query = base_query or query
  original_queries[chat_id] = base_query
  trim_dict(original_queries, 2000)
  if is_new:
    if extract_music_link(query) or extract_video_search_url(query):
      status_text = "🔗 Разбираю ссылку и ищу трек..."
    elif len(query.split()) >= 3 and len(query) >= 12:
      status_text = "🔎 Ищу по названию и словам песни..."
    else:
      status_text = "🔍 Ищу варианты..."
    msg = bot.reply_to(message, status_text)
  else:
    msg = message
  def worker():
    try:
      max_possible = max_search_limit(user_id)
      user_limit = int((user_settings.get(str(user_id)) or {}).get("search_limit", 10))
      effective_limit = max(5, min(max_possible, user_limit))
      if is_random:
        all_tracks = cached_soundcloud_search(query, 50, "track", strict=False)
      elif is_filter:
        all_tracks = cached_soundcloud_search(query, PAGED_FETCH_COUNT, "track", strict=False)
      else:
        all_tracks = cached_unified_music_search(query, PAGED_FETCH_COUNT)
      if is_random:
        if len(all_tracks) >= effective_limit:
          tracks = random.sample(all_tracks, effective_limit)
        else:
          tracks = list(all_tracks)
          random.shuffle(tracks)
      else:
        start = (page - 1) * effective_limit
        tracks = all_tracks[start:start + effective_limit]
      if not tracks:
        bot.edit_message_text("❌ Больше ничего не найдено.", chat_id, msg.message_id, reply_markup=None)
        return
      sid = store_tracks(tracks)
      markup = InlineKeyboardMarkup(row_width=1)
      for i, track in enumerate(tracks):
        prefix = f"🎵 {i+1}. "
        title = str(track.get("title") or "Без названия").strip()
        max_title_length = max(12, 60 - len(prefix))
        if len(title) > max_title_length:
          shortened = title[:max_title_length - 1].rstrip()
          word_boundary = shortened.rsplit(" ", 1)[0] if " " in shortened else shortened
          if len(word_boundary) >= max_title_length // 2:
            shortened = word_boundary
          title = shortened.rstrip(" -–—|,.;:") + "…"
        markup.add(InlineKeyboardButton(text=f"{prefix}{title}", callback_data=f"dl_{sid}_{i}"))
      nav_buttons = []
      if is_random:
        nav_buttons.append(InlineKeyboardButton(
          text="🎲 Ещё случайных", callback_data=f"randpage_{page+1}_{qid(base_query)}"))
      else:
        if page > 1:
          nav_buttons.append(InlineKeyboardButton(
            text="⬅️ Назад", callback_data=f"page_{page-1}_{qid(query, base_query)}"))
        if page * effective_limit < len(all_tracks):
          nav_buttons.append(InlineKeyboardButton(
            text="🔄 Ещё", callback_data=f"page_{page+1}_{qid(query, base_query)}"))
      if nav_buttons:
        markup.row(*nav_buttons)
      if is_filter:
        markup.row(InlineKeyboardButton(text="🔙 Назад к обычному", callback_data=f"back_{qid(base_query)}"))
      else:
        base_id = qid(base_query)
        markup.row(
          InlineKeyboardButton(text="⚡ Speed Up", callback_data=f"filter_{base_id}_speedup"),
          InlineKeyboardButton(text="🐢 Slowed", callback_data=f"filter_{base_id}_slowed")
        )
      prefix = "🎲 Случайная подборка." if is_random else f"🎧 Страница {page}."
      bot.edit_message_text(f"{prefix} Запрос: {query[:200]}", chat_id, msg.message_id, reply_markup=markup)
    except Exception as e:
      report_error(f"Ошибка поиска «{query}»", e)
      try:
        bot.edit_message_text("❌ Ошибка поиска.", chat_id, msg.message_id)
      except Exception:
        pass
  threading.Thread(target=worker, daemon=True).start()
@bot.callback_query_handler(func=lambda call: call.data in ("tosearch", "back_to_search"))
def handle_back_to_search(call):
  bot.answer_callback_query(call.id)
  chat_id = call.message.chat.id
  query = original_queries.get(chat_id, "музыка")
  search_music_by_query(call.message, query=query, user_id=call.from_user.id, page=1, is_new=True)
@bot.callback_query_handler(func=lambda call: call.data.startswith(("page_", "randpage_", "filter_", "back_")))
def handle_navigation(call):
  data = call.data.split("_")
  user_id = call.from_user.id
  kind = data[0]
  key = data[2] if kind in ("page", "randpage") and len(data) >= 3 else (data[1] if len(data) >= 2 else "")
  stored = get_query(key)
  if not stored:
    return bot.answer_callback_query(call.id, "⌛ Поиск устарел. Отправь запрос заново.", show_alert=True)
  bot.answer_callback_query(call.id)
  query, base = stored
  try:
    if kind == "page":
      page = int(data[1])
      search_music_by_query(call.message, query=query, user_id=user_id, page=page,
                                  is_filter=(query != base), base_query=base)
    elif kind == "randpage":
      page = int(data[1])
      search_music_by_query(call.message, query=random_query(base), user_id=user_id, page=page,
                                  is_random=True, base_query=base)
    elif kind == "filter":
      filter_type = data[2] if len(data) >= 3 else "slowed"
      if filter_type not in FILTER_QUERY:
        return
      search_music_by_query(call.message, query=f"{query} {FILTER_QUERY[filter_type]}", user_id=user_id,
                                  page=1, is_filter=True, base_query=query)
    elif kind == "back":
      search_music_by_query(call.message, query=query, user_id=user_id, page=1)
  except (ValueError, IndexError):
    pass
def send_track(chat_id, track, effect="none", status_msg_id=None, user_id=None, fallback_tracks=None):
  user_id = user_id or chat_id
  if effect not in VIP_EFFECTS:
    effect = "none"
  if effect != "none" and not is_user_vip(user_id):
    effect = "none"
  track_url = track["url"]
  title = track["title"]
  uploader = track["uploader"]
  workdir = None
  def finish_ok(shown_title, shown_uploader, info=None, delivered_track=None):
    alternate_used = bool(
      delivered_track
      and str(delivered_track.get("url") or "") != track_url
    )
    if status_msg_id:
      markup = InlineKeyboardMarkup()
      markup.add(InlineKeyboardButton(text="🔍 Найти другой трек", callback_data="tosearch"))
      try:
        if alternate_used:
          text = (
            "✅ Первый вариант оказался недоступен.\n"
            "Подобрана похожая доступная версия:\n\n"
          )
        else:
          text = ""
        text += f"▶️ <b>Плеер:</b>\n🎵 {esc(str(shown_title))}\n🧑‍🎤 {esc(str(shown_uploader))}"
        attribution = audius_attribution_caption(info) if info else None
        if attribution:
          text += "\n\n" + esc(attribution)
        bot.edit_message_text(
          text=text,
          chat_id=chat_id, message_id=status_msg_id,
          parse_mode="HTML", reply_markup=markup
        )
      except Exception as e:
        print(f"Не удалось обновить статус плеера: {e!r}")
    elif alternate_used:
      try:
        bot.send_message(
          chat_id,
          f"✅ Первый вариант недоступен. Отправлена похожая версия: {shown_title} — {shown_uploader}"
        )
      except Exception:
        pass
    count_download()
  try:
    cached_file_id = audio_cache.get(track_url)
    if effect == "none" and cached_file_id and not str(cached_file_id).startswith("http"):
      try:
        bot.send_audio(chat_id, cached_file_id, title=title, performer=uploader)
        finish_ok(title, uploader, delivered_track=track)
        return
      except Exception as e:
        print(f"file_id из кэша не сработал, качаем заново: {e}")
        audio_cache.pop(track_url, None)
    # Stream-режим: не скачиваем аудио на сервер, отдаём Telegram прямой URL.
    # Telegram скачает со своей инфраструктуры — слушаем в чате, не выходя.
    # Эффекты (VIP) всё равно требуют скачивания и обработки.
    if effect == "none":
      try:
        stream_url = get_track_stream_url(track)
        try:
          sent = bot.send_audio(
            chat_id, stream_url, title=title, performer=uploader
          )
          finish_ok(title, uploader, delivered_track=track)
          return
        except Exception as e:
          print(f"Stream-отправка по URL не сработала, падаем на скачивание: {e!r}")
      except Exception as e:
        print(f"Не удалось получить stream-URL для {track_url}: {e!r}")
    with download_slots:
      workdir = tempfile.mkdtemp(prefix="trk_")
      delivered_track, info, audio_filename, thumbnail_filename = prepare_track_with_alternates(
        track,
        workdir,
        effect,
        fallback_tracks=fallback_tracks,
        max_attempts=4,
      )
      out_title = info.get("title", delivered_track.get("title", title))
      if effect != "none":
        out_title = f"{out_title} ({EFFECT_NAMES[effect]})"
      out_uploader = info.get("uploader", delivered_track.get("uploader", uploader))
      with open(audio_filename, "rb") as audio:
        thumb_file = open(thumbnail_filename, "rb") if thumbnail_filename and os.path.exists(thumbnail_filename) else None
        try:
          sent = bot.send_audio(
            chat_id, audio, title=out_title,
            performer=out_uploader, thumbnail=thumb_file,
            caption=audius_attribution_caption(info)
          )
        finally:
          if thumb_file:
            thumb_file.close()
    if effect == "none":
      cache_audio(delivered_track.get("url") or track_url, sent.audio.file_id)
    finish_ok(out_title, out_uploader, info, delivered_track=delivered_track)
  except Exception as e:
    report_error(f"Ошибка загрузки трека {track_url}", e)
    reason = explain_error(e)
    text = f"❌ Не удалось скачать «{title[:80]}» и не нашлось достаточно похожей доступной версии."
    if reason:
      text += f"\n{reason}"
    try:
      if status_msg_id:
        bot.edit_message_text(text, chat_id, status_msg_id)
      else:
        bot.send_message(chat_id, text)
    except Exception as send_error:
      print(f"Не удалось сообщить об ошибке: {send_error}")
  finally:
    if workdir:
      shutil.rmtree(workdir, ignore_errors=True)
@bot.callback_query_handler(func=lambda call: call.data.startswith("dlfx_"))
def handle_download_effect_callback(call):
  chat_id = call.message.chat.id
  parts = call.data.split("_")
  if len(parts) != 4 or not parts[2].isdigit():
    return bot.answer_callback_query(call.id)
  sid, index, effect = parts[1], int(parts[2]), parts[3]
  if not check_user_subscription(call.from_user.id):
    return bot.answer_callback_query(call.id, "❌ Сначала подпишись на группу", show_alert=True)
  if effect != "none" and effect not in VIP_EFFECTS:
    return bot.answer_callback_query(call.id)
  if effect != "none" and not is_user_vip(call.from_user.id):
    return bot.answer_callback_query(call.id, "👑 Эффекты доступны только с VIP (/vip)", show_alert=True)
  user_tracks = tracks_cache.get(sid, [])
  if index >= len(user_tracks):
    return bot.answer_callback_query(call.id, "❌ Трек не найден в кэше. Повтори поиск.", show_alert=True)
  track = user_tracks[index]
  bot.answer_callback_query(call.id, "⏳ Обрабатываю трек...")
  try:
    bot.edit_message_text(
      f"⏳ Готовлю трек: {track['title'][:60]}\nЭффект: {EFFECT_NAMES.get(effect, 'обычный звук')}",
      chat_id, call.message.message_id
    )
  except Exception:
    pass
  threading.Thread(
    target=send_track,
    args=(chat_id, track, effect, call.message.message_id, call.from_user.id),
    kwargs={"fallback_tracks": user_tracks},
    daemon=True
  ).start()
@bot.callback_query_handler(func=lambda call: call.data.startswith("dl_"))
def handle_download_callback(call):
  chat_id = call.message.chat.id
  register_user(chat_id)
  if not check_user_subscription(call.from_user.id):
    bot.answer_callback_query(call.id, "❌ Сначала подпишись на группу", show_alert=True)
    send_subscription_prompt(chat_id)
    return
  parts = call.data.split("_")
  if len(parts) != 3 or not parts[2].isdigit():
    return bot.answer_callback_query(call.id, "⌛ Кнопка устарела. Повтори поиск.", show_alert=True)
  sid, index = parts[1], int(parts[2])
  user_tracks = tracks_cache.get(sid, [])
  if index >= len(user_tracks):
    bot.answer_callback_query(call.id, "❌ Трек не найден в кэше. Повтори поиск.", show_alert=True)
    return
  track = user_tracks[index]
  title = track["title"]
  uploader = track["uploader"]
  if is_user_vip(call.from_user.id):
    bot.answer_callback_query(call.id)
    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
      InlineKeyboardButton("🔊 Обычный", callback_data=f"dlfx_{sid}_{index}_none"),
      InlineKeyboardButton("🔉 Bass Boost", callback_data=f"dlfx_{sid}_{index}_bassboost"),
      InlineKeyboardButton("🎧 8D", callback_data=f"dlfx_{sid}_{index}_8d"),
      InlineKeyboardButton("🐢 Slowed", callback_data=f"dlfx_{sid}_{index}_slowed"),
      InlineKeyboardButton("⚡ Nightcore", callback_data=f"dlfx_{sid}_{index}_nightcore"),
    )
    markup.row(InlineKeyboardButton("🔙 К поиску", callback_data="tosearch"))
    bot.send_message(chat_id, f"🎚 <b>Выбери звук для:</b>\n🎵 {esc(title)}", parse_mode="HTML", reply_markup=markup)
    return
  bot.answer_callback_query(call.id, f"📥 Загружаю: {title[:30]}...")
  status_msg = bot.send_message(
    chat_id,
    f"⏳ <b>Скачиваю трек:</b>\n🎵 {esc(title)}\n🧑‍🎤 {esc(uploader)}\n\n<i>Подожди пару секунд...</i>",
    parse_mode="HTML"
  )
  threading.Thread(
    target=send_track,
    args=(chat_id, track, "none", status_msg.message_id, call.from_user.id),
    kwargs={"fallback_tracks": user_tracks},
    daemon=True
  ).start()
def validate_miniapp_request(handler, raw_init_data=None):
  raw = raw_init_data if raw_init_data is not None else handler.headers.get("X-Telegram-Init-Data", "")
  if not raw or len(raw) > 8192:
    return None
  try:
    fields = dict(parse_qsl(raw, keep_blank_values=True))
    received_hash = fields.pop("hash", None)
    if not received_hash or "user" not in fields or "auth_date" not in fields:
      return None
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret_key = hmac.new(b"WebAppData", API_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash):
      return None
    auth_date = int(fields["auth_date"])
    if auth_date > time.time() + 60 or time.time() - auth_date > 86400:
      return None
    user = json.loads(fields["user"])
    if not isinstance(user, dict) or not user.get("id"):
      return None
    return user
  except Exception as e:
    print(f"Ошибка проверки Telegram initData: {e}")
    return None
def api_json(handler, status, payload):
  handler._send_json(status, payload)
def get_user_settings(user_id):
  user_key = str(user_id)
  if user_key not in user_settings or not isinstance(user_settings[user_key], dict):
    user_settings[user_key] = {"search_limit": 10}
  settings = user_settings[user_key]
  settings.setdefault("search_limit", 10)
  settings.setdefault("favorites", [])
  if settings.pop("history", None) is not None:
    request_save()
  settings.setdefault("playlists", [])
  settings.setdefault("theme", "default")
  return settings
def best_soundcloud_thumbnail(info):
  if not isinstance(info, dict):
    return ""
  candidates = []
  for key in ("thumbnail", "artwork_url"):
    if info.get(key):
      candidates.append(info[key])
  for item in (info.get("thumbnails") or []):
    if isinstance(item, dict) and item.get("url"):
      candidates.append(item["url"])
  for candidate in reversed(candidates):
    url = str(candidate).strip()
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname and ("sndcdn.com" in parsed.hostname or "soundcloud.com" in parsed.hostname):
      url = url.replace("-large.", "-t500x500.")
      return url[:1000]
  return ""
def best_thumbnail(info):
  """Общая поддержка обложек: SoundCloud (sndcdn) и YouTube (ytimg)."""
  if not isinstance(info, dict):
    return ""
  candidates = []
  for key in ("thumbnail", "artwork_url"):
    if info.get(key):
      candidates.append(info[key])
  for item in (info.get("thumbnails") or []):
    if isinstance(item, dict) and item.get("url"):
      candidates.append(item["url"])
  for candidate in reversed(candidates):
    url = str(candidate).strip()
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
      continue
    if "sndcdn.com" in host or "soundcloud.com" in host:
      url = url.replace("-large.", "-t500x500.")
      return url[:1000]
    if "ytimg.com" in host or "youtube.com" in host:
      return url[:1000]
  return ""
_cookies_logged = False

def _yt_cookie_file():
  """Путь к cookies.txt для yt-dlp (Netscape-формат).

  Поддерживается два способа:
  1. YT_COOKIES_FILE=/path/to/cookies.txt — путь к файлу на диске.
  2. YT_COOKIES_TEXT="<текст cookies>" — сам текст cookies в переменной
     окружения (удобно для Render/Docker/cloud, где не хочется uploadить
     файл). Текст сохраняется в временный файл и используется как-обычно.

  YouTube с серверных IP часто отвечает «Sign in to confirm you're not a bot».
  Подключение cookies из браузера (через extension или экспорт) fix-ит это.
  """
  global _cookies_logged
  path = str(os.environ.get("YT_COOKIES_FILE") or "").strip()
  if path and os.path.exists(path):
    if not _cookies_logged:
      _log_cookies_loaded(path)
      _cookies_logged = True
    return path
  text = str(os.environ.get("YT_COOKIES_TEXT") or "").strip()
  if text and ".com" in text:
    fd, tmp = tempfile.mkstemp(suffix=".txt", prefix="yt_cookies_")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
      fh.write(text)
    if not _cookies_logged:
      _log_cookies_loaded(tmp, text)
      _cookies_logged = True
    return tmp
  if not _cookies_logged:
    _log_cookies_missing()
    _cookies_logged = True
  return ""

def _log_cookies_loaded(path, text=None):
  """Отладочная строка: cookies приняты — что и в каком объёме."""
  try:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
      lines = [ln for ln in fh.read().splitlines() if ln.strip()]
    print(f"✅ Cookies для YouTube подключены: файл={path}, строк={len(lines)}")
    _analyze_cookies(lines)
  except OSError as e:
    print(f"⚠️ Cookies файл не читается ({path}): {e!r}")

def _analyze_cookies(lines):
  """Проверка cookies на полезность для YouTube: домены, ключевые cookie,
  истёкшие записи. HttpOnly-cookies (#HttpOnly_...) учитываются."""
  domains = {}
  expired = 0
  now = int(time.time())
  key_cookies = {
    "VISITOR_INFO1_LIVE", "YSC", "CONSENT", "SOCS",
    "PREF", "VISITOR_PRIVACY_METADATAS", "__Secure-YEC",
    "VISITOR_INFO1_LIVE", "YSC", "GPS",
  }
  present = set()
  total_cookie_lines = 0
  for ln in lines:
    if not ln.strip():
      continue
    # HttpOnly cookies: "#HttpOnly_.domain\tTRUE\t/..."
    work = ln
    if work.startswith("#HttpOnly_"):
      work = work[len("#HttpOnly_"):]
    elif work.startswith("#"):
      continue
    parts = work.split("\t")
    if len(parts) < 7:
      continue
    total_cookie_lines += 1
    domain = parts[0].strip().lstrip(".")
    expiry = parts[4].strip()
    name = parts[5].strip()
    domains[domain] = domains.get(domain, 0) + 1
    if name in key_cookies:
      present.add(name)
    if expiry.isdigit() and int(expiry) < now:
      expired += 1
  print(f"  Домены: {', '.join(f'{d} ({n})' for d, n in sorted(domains.items()))}")
  print(f"  Ключевые cookies: {', '.join(sorted(present)) if present else 'НИКОЛЬКИХ'}")
  print(f"  Истекших записей: {expired}")
  if "youtube.com" not in domains:
    print("  ⚠️ В файле нет cookies для youtube.com — скачивание YouTube не будет работать!")
  elif total_cookie_lines and expired == total_cookie_lines:
    print("  ⚠️ Все cookie истекали — нужно повторно экспортировать cookies из браузера.")
  # Критичные cookies для бот-проверки YouTube
  missing_critical = {"VISITOR_INFO1_LIVE", "YSC", "CONSENT"} - present
  if "youtube.com" in domains and missing_critical:
    print(f"  ⚠️ Отсутствуют критичные cookies для YouTube: {', '.join(sorted(missing_critical))}. "
          "YouTube не пройдёт бот-проверку. Загляните в youtube.com (обязательно войдите в аккаунт, "
          "просмотрите 1-2 видео) и повторно экспортируйте cookies через Cookie-Editor.")

def _log_cookies_missing():
  """Отладочная строка: cookies не найдены ни в YT_COOKIES_FILE, ни в YT_COOKIES_TEXT."""
  print(
    "⚠️ Cookies для YouTube НЕ подключены: "
    "не задан YT_COOKIES_FILE и YT_COOKIES_TEXT пуст/отсутствует. "
    "На Render добавьте переменную YT_COOKIES_TEXT со всем содержимым cookies.txt."
  )
def _youtube_opts(base):
  """Общие yt-dlp-настройки для YouTube с опциональным подключением cookies."""
  opts = dict(base)
  cookies = _yt_cookie_file()
  if cookies:
    opts["cookiefile"] = cookies
  # Попытка обойти гео-ограничения видео/треков.
  opts.setdefault("geo_bypass", True)
  return opts
def resolve_youtube_metadata(track_url):
  options = _youtube_opts({
    "quiet": True, "no_warnings": True, "noplaylist": True,
    "skip_download": True, "socket_timeout": 15,
    "retries": 1, "extractor_retries": 1,
  })
  with yt_dlp.YoutubeDL(options) as ydl:
    return ydl.extract_info(track_url, download=False)
def _youtube_flat_search(query, count=30):
  ydl_opts = _youtube_opts({
    "extract_flat": True, "quiet": True, "no_warnings": True,
    "socket_timeout": 15, "retries": 1, "extractor_retries": 1,
    "ignoreerrors": True, "skip_download": True,
  })
  with yt_dlp.YoutubeDL(ydl_opts) as ydl:
    result = ydl.extract_info(f"ytsearch{count}:{query}", download=False)
  tracks = []
  for item in ((result or {}).get("entries") or []):
    if not item:
      continue
    url = entry_url(item)
    if not url:
      continue
    normalized = normalize_miniapp_track({
      "url": url,
      "title": item.get("title"),
      "uploader": item.get("uploader") or item.get("channel") or item.get("artist"),
      "thumbnail": best_thumbnail(item),
      "duration": item.get("duration"),
      "source": "youtube",
    })
    if normalized:
      tracks.append(normalized)
  return tracks
def normalize_miniapp_track(raw):
  if not isinstance(raw, dict):
    return None
  track_url = str(raw.get("url", "")).strip()
  parsed = urlparse(track_url)
  host = (parsed.hostname or "").lower()
  if parsed.scheme != "https":
    return None
  is_soundcloud = host == "soundcloud.com" or host.endswith(".soundcloud.com")
  is_audius = host == "audius.co" or host.endswith(".audius.co")
  is_archive = host in ("archive.org", "www.archive.org") and parsed.path.startswith("/details/")
  is_youtube = host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "youtube-nocookie.com")
  inferred_source = "internet_archive" if is_archive else "audius" if is_audius else "youtube" if is_youtube else "soundcloud" if is_soundcloud else ""
  source = str(raw.get("source") or inferred_source).lower()
  if source == "soundcloud" and not is_soundcloud:
    return None
  if source == "audius" and not is_audius:
    return None
  if source == "internet_archive" and not is_archive:
    return None
  if source == "youtube" and not is_youtube:
    return None
  if source not in ("soundcloud", "audius", "internet_archive", "youtube"):
    return None
  thumbnail = str(raw.get("thumbnail") or "").strip()[:1000]
  thumb_parsed = urlparse(thumbnail)
  if thumbnail and not (thumb_parsed.scheme == "https" and thumb_parsed.hostname):
    thumbnail = ""
  try:
    duration = int(float(raw.get("duration"))) if raw.get("duration") is not None else None
  except (TypeError, ValueError):
    duration = None
  result = {
    "url": track_url,
    "title": str(raw.get("title") or "Без названия")[:180],
    "uploader": str(raw.get("uploader") or "Неизвестен")[:120],
    "thumbnail": thumbnail,
    "duration": duration,
    "source": source,
  }
  if source == "audius":
    result["audius_id"] = str(raw.get("audius_id") or raw.get("id") or "")[:100]
  elif source == "internet_archive":
    parts = [part for part in parsed.path.split("/") if part]
    identifier = str(raw.get("ia_identifier") or (parts[1] if len(parts) >= 2 else "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", identifier):
      return None
    result["ia_identifier"] = identifier
    result["ia_file_name"] = str(raw.get("ia_file_name") or "")[:240]
    result["license_url"] = str(raw.get("license_url") or "")[:500]
  return result
def resolve_soundcloud_metadata(track_url):
  options = {
    "quiet": True, "no_warnings": True, "skip_download": True,
    "noplaylist": True, "socket_timeout": 12, "retries": 1,
    "extractor_retries": 1
  }
  with yt_dlp.YoutubeDL(options) as ydl:
    info = ydl.extract_info(track_url, download=False)
  return info or {}
def fill_missing_track_covers(tracks, max_items=12):
  missing = [i for i, track in enumerate(tracks)
               if isinstance(track, dict) and not track.get("thumbnail") and track.get("url")
               and str(track.get("source") or "soundcloud") == "soundcloud"][:max_items]
  if not missing:
    return False
  changed = False
  with ThreadPoolExecutor(max_workers=3) as pool:
    jobs = {pool.submit(resolve_soundcloud_metadata, tracks[i]["url"]): i for i in missing}
    for job in as_completed(jobs):
      index = jobs[job]
      try:
        info = job.result()
        cover = best_soundcloud_thumbnail(info)
        if cover:
          tracks[index]["thumbnail"] = cover
          changed = True
        if info.get("title") and tracks[index].get("title") in ("", "Без названия"):
          tracks[index]["title"] = str(info["title"])[:180]
          changed = True
        if info.get("uploader") and tracks[index].get("uploader") in ("", "Неизвестен"):
          tracks[index]["uploader"] = str(info["uploader"])[:120]
          changed = True
      except Exception as e:
        print(f"Не удалось обновить обложку трека: {e}")
  return changed
def miniapp_is_subscribed(user_id):
  return check_user_subscription(user_id)
def handle_miniapp_get_data(handler):
  user = validate_miniapp_request(handler)
  if not user:
    return api_json(handler, 401, {"error": "Открой приложение через Telegram, чтобы авторизоваться."})
  uid = user["id"]
  settings = get_user_settings(uid)
  changed = False
  vip = is_user_vip(uid)
  if not vip:
    if settings.get("theme", "default") != "default":
      settings["theme"] = "default"
      changed = True
    if int(settings.get("search_limit", 10)) > 25:
      settings["search_limit"] = 25
      changed = True
  if changed:
    request_save()
  api_json(handler, 200, {
    "user": {"id": uid, "first_name": user.get("first_name", "Музыка")},
    "search_limit": int(settings.get("search_limit", 10)),
    "favorites": settings.get("favorites", []),
    "playlists": settings.get("playlists", []),
    "is_vip": vip,
    "vip_expires": get_vip_expires(uid),
    "theme": settings.get("theme", "default")
  })
  def background():
    try:
      covers_changed = fill_missing_track_covers(settings.get("favorites", []), max_items=10)
      if covers_changed:
        request_save()
    except Exception as e:
      print(f"Фоновое обновление обложек не удалось: {e!r}")
    favs = settings.get("favorites", [])
    if favs:
      prewarm_tracks_stream_urls(favs[:20])
  threading.Thread(target=background, daemon=True).start()
def handle_miniapp_search(handler, query_params):
  user = validate_miniapp_request(handler)
  if not user:
    return api_json(handler, 401, {"error": "Открой приложение через Telegram."})
  if not miniapp_is_subscribed(user["id"]):
    return api_json(handler, 403, {
      "error": "Сначала вступи в нашу группу (или купи VIP).",
      "subscription_required": True,
      "invite_url": INVITE_URL
    })
  query = str((query_params.get("q") or [""])[0]).strip()[:1200]
  search_type = str((query_params.get("type") or ["track"])[0]).strip().lower()
  if not query:
    return api_json(handler, 400, {"error": "Введи имя автора, название трека или ссылку."})
  settings = get_user_settings(user["id"])
  max_possible = max_search_limit(user["id"])
  limit = max(5, min(max_possible, int(settings.get("search_limit", 10))))
  try:
    fetch_count = min(100, max(30, limit * 3) if search_type == "author" else max(30, limit * 2))
    if search_type == "author":
      tracks = cached_soundcloud_search(query, fetch_count, "author")
    else:
      tracks = cached_unified_music_search(query, fetch_count)
    if search_type == "author":
      q_low = query.lower()
      exact_author = [t for t in tracks if q_low in (t.get("uploader") or "").lower()]
      other_author = [t for t in tracks if q_low not in (t.get("uploader") or "").lower()]
      tracks = (exact_author + other_author)[:limit]
    else:
      tracks = tracks[:limit]
    missing = [i for i, track in enumerate(tracks)
                   if not track.get("thumbnail") and str(track.get("source") or "soundcloud") == "soundcloud"][:min(8, len(tracks))]
    if missing:
      with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {pool.submit(resolve_soundcloud_metadata, tracks[i]["url"]): i for i in missing}
        for job in as_completed(jobs):
          idx = jobs[job]
          try:
            metadata = job.result()
            cover = best_soundcloud_thumbnail(metadata)
            if cover:
              tracks[idx]["thumbnail"] = cover
            if metadata.get("duration") and not tracks[idx].get("duration"):
              tracks[idx]["duration"] = int(metadata["duration"])
          except Exception as e:
            print(f"Не удалось получить метаданные трека: {e}")
    if tracks:
      threading.Thread(target=prewarm_tracks_stream_urls, args=(tracks[:2],), daemon=True).start()
    api_json(handler, 200, {"tracks": tracks, "query": query})
  except Exception as e:
    report_error(f"Ошибка поиска Mini App «{query}»", e)
    api_json(handler, 500, {"error": "Не удалось выполнить поиск. Попробуй ещё раз."})
def _duration_seconds(value):
  try:
    result = float(value)
    return result if result > 0 else None
  except (TypeError, ValueError):
    return None
def _validate_stream_metadata(expected_track, actual_info, source_name):
  expected_track = expected_track or {}
  actual_info = actual_info or {}
  expected_duration = _duration_seconds(expected_track.get("duration"))
  actual_duration = _duration_seconds(actual_info.get("duration"))
  if expected_duration and actual_duration:
    allowed_difference = max(12.0, expected_duration * 0.20)
    difference = abs(actual_duration - expected_duration)
    if difference > allowed_difference:
      raise RuntimeError(
        f"{source_name} вернул аудио другой длительности: "
        f"в карточке {int(expected_duration)} сек., источник {int(actual_duration)} сек."
      )
  expected_title = str(expected_track.get("title") or "").strip()
  actual_title = str(actual_info.get("title") or "").strip()
  if expected_title and actual_title:
    actual_candidate = {
      "title": actual_title,
      "uploader": actual_info.get("uploader") or actual_info.get("artist") or actual_info.get("creator") or "",
    }
    if not _track_matches_track_query(actual_candidate, expected_title):
      raise RuntimeError(
        f"{source_name} вернул другую композицию: «{actual_info.get('title', '')}»"
      )
  expected_artist = norm_text(expected_track.get("uploader"))
  actual_artist = norm_text(
    actual_info.get("uploader") or actual_info.get("artist") or actual_info.get("creator")
  )
  if expected_artist and actual_artist and expected_artist not in ("неизвестен", "неизвестный автор"):
    from difflib import SequenceMatcher
    expected_words = set(expected_artist.split())
    actual_words = set(actual_artist.split())
    artist_coverage = len(expected_words & actual_words) / max(1, len(expected_words))
    artist_similarity = SequenceMatcher(None, expected_artist, actual_artist).ratio()
    if artist_similarity < 0.35 and artist_coverage < 0.5:
      raise RuntimeError(
        f"{source_name} вернул другого исполнителя: «{actual_info.get('uploader') or actual_info.get('artist') or actual_info.get('creator')}»"
      )
def get_soundcloud_stream_url(track):
  if isinstance(track, str):
    track = {"url": track}
  track_url = str((track or {}).get("url") or "").strip()
  if not track_url:
    raise RuntimeError("Не указана ссылка SoundCloud")
  now = time.time()
  with stream_cache_lock:
    cached = stream_url_cache.get(track_url)
    if cached and len(cached) >= 3 and now - cached[1] < STREAM_CACHE_TTL:
      _validate_stream_metadata(track, cached[2], "SoundCloud")
      return cached[0]
    if cached:
      stream_url_cache.pop(track_url, None)
  options = {
    "format": "bestaudio[protocol^=http]/bestaudio/best",
    "quiet": True, "no_warnings": True, "noplaylist": True,
    "skip_download": True, "socket_timeout": 15,
    "retries": 1, "extractor_retries": 1
  }
  with yt_dlp.YoutubeDL(options) as ydl:
    info = ydl.extract_info(track_url, download=False)
  if not isinstance(info, dict):
    raise RuntimeError("SoundCloud не вернул метаданные выбранного трека")
  _validate_stream_metadata(track, info, "SoundCloud")
  direct_url = info.get("url")
  if not direct_url:
    formats = info.get("requested_formats") or info.get("formats") or []
    audio_formats = [f for f in formats if f.get("url") and f.get("acodec") not in (None, "none")]
    if audio_formats:
      audio_formats.sort(key=lambda f: (f.get("vcodec") == "none", f.get("abr") or 0), reverse=True)
      direct_url = audio_formats[0]["url"]
  if not direct_url or urlparse(direct_url).scheme not in ("http", "https"):
    raise RuntimeError("SoundCloud не вернул прямую ссылку на аудио")
  cache_meta = {
    "title": info.get("title"),
    "uploader": info.get("uploader") or info.get("artist"),
    "duration": info.get("duration"),
  }
  with stream_cache_lock:
    stream_url_cache[track_url] = (direct_url, now, cache_meta)
    if len(stream_url_cache) > 1000:
      stream_url_cache.pop(next(iter(stream_url_cache)))
  return direct_url
def get_audius_stream_url(track_id, expected_track=None):
  track_id = str(track_id or "").strip()
  if not track_id:
    raise RuntimeError("Не удалось определить ID трека Audius")
  raw = _get_audius_track_details(track_id)
  if not audius_track_allowed(raw, require_download=False):
    raise RuntimeError("Audius не разрешает воспроизведение этой версии")
  candidate = audius_candidate(raw)
  if candidate:
    _validate_stream_metadata(expected_track, candidate, "Audius")
  return f"{AUDIUS_API_BASE}/tracks/{track_id}/stream"
_PIPED_INSTANCES = [
  "https://pipedapi.kavin.rocks",
  "https://pipedapi.adminforge.de",
  "https://pipedapi.reallyaweso.me",
  "https://pipedapi.leptons.xyz",
  "https://piapi.ggtyler.dev",
  "https://pipedapi.lunar.icu",
  "https://pipedapi.nosebs.ru",
  "https://pipedapi.orangenet.cc",
  "https://pipedapi.owo.si",
  "https://pipedapi.drgns.space",
  "https://pipedapi.ducks.party",
]
_PIPED_INSTANCE_CACHE = []
_PIPED_INSTANCE_CACHE_TS = 0.0
def _piped_instances():
  """Активные Piped API-инстансы. Сначала список из cache, потом静态ный fallback."""
  global _PIPED_INSTANCE_CACHE, _PIPED_INSTANCE_CACHE_TS
  now = time.time()
  if _PIPED_INSTANCE_CACHE and now - _PIPED_INSTANCE_CACHE_TS < 300:
    return _PIPED_INSTANCE_CACHE
  return list(_PIPED_INSTANCES)
def _piped_stream_url(video_id):
  """Получение прямого audio-URL для YouTube через Piped API.

  Используется как fallback, когда yt-dlp падает с бот-проверкой
  «Sign in to confirm you're not a bot». Piped-инстансы имеют чистые IP
  и отдают прямой audio-URL без cookies.
  """
  video_id = str(video_id or "").strip()
  if not video_id:
    return ""
  for instance in _piped_instances():
    try:
      payload = _http_json(
        f"{instance}/streams/{quote(video_id)}",
        timeout=8,
      )
      if isinstance(payload, dict):
        audio_url = str(payload.get("url") or "").strip()
        if audio_url and urlparse(audio_url).scheme in ("http", "https"):
          meta = {
            "title": payload.get("title"),
            "uploader": payload.get("uploader") or payload.get("uploaderName"),
            "duration": payload.get("duration"),
          }
          with stream_cache_lock:
            stream_url_cache[video_id] = (audio_url, time.time(), meta)
          return audio_url
    except Exception as e:
      print(f"Piped instance {instance} не сработал для {video_id}: {e!r}")
      continue
  return ""
def get_youtube_stream_url(track):
  track_url = str((track or {}).get("url") or "").strip()
  if not track_url:
    raise RuntimeError("Не указана ссылка YouTube")
  now = time.time()
  with stream_cache_lock:
    cached = stream_url_cache.get(track_url)
    if cached and len(cached) >= 3 and now - cached[1] < STREAM_CACHE_TTL:
      _validate_stream_metadata(track, cached[2], "YouTube")
      return cached[0]
    if cached:
      stream_url_cache.pop(track_url, None)
  options = _youtube_opts({
    "format": "bestaudio[protocol^=http]/bestaudio/best",
    "quiet": True, "no_warnings": True, "noplaylist": True,
    "skip_download": True, "socket_timeout": 15,
    "retries": 1, "extractor_retries": 1,
  })
  try:
    with yt_dlp.YoutubeDL(options) as ydl:
      info = ydl.extract_info(track_url, download=False)
  except Exception as yt_error:
    # yt-dlp пал (бот-проверка, гео-блок) — пробуем Piped-fallback без cookies.
    print(f"yt-dlp не смог получить YouTube stream для {track_url}: {yt_error!r}")
    video_id = _youtube_video_id(track_url)
    if video_id:
      piped_url = _piped_stream_url(video_id)
      if piped_url:
        print(f"Piped-fallback сработал для {track_url}: {piped_url[:60]}")
        return piped_url
    raise RuntimeError(f"YouTube не удалось получить stream: {yt_error}")
  if not isinstance(info, dict):
    raise RuntimeError("YouTube не вернул метаданные выбранного трека")
  _validate_stream_metadata(track, info, "YouTube")
  direct_url = info.get("url")
  if not direct_url:
    formats = info.get("requested_formats") or info.get("formats") or []
    audio_formats = [f for f in formats if f.get("url") and f.get("acodec") not in (None, "none")]
    if audio_formats:
      audio_formats.sort(key=lambda f: (f.get("vcodec") == "none", f.get("abr") or 0), reverse=True)
      direct_url = audio_formats[0]["url"]
  if not direct_url or urlparse(direct_url).scheme not in ("http", "https"):
    raise RuntimeError("YouTube не вернул прямую ссылку на аудио")
  cache_meta = {
    "title": info.get("title"),
    "uploader": info.get("uploader") or info.get("artist") or info.get("channel"),
    "duration": info.get("duration"),
  }
  with stream_cache_lock:
    stream_url_cache[track_url] = (direct_url, now, cache_meta)
    if len(stream_url_cache) > 1000:
      stream_url_cache.pop(next(iter(stream_url_cache)))
  return direct_url
def _youtube_video_id(track_url):
  parsed = urlparse(str(track_url or ""))
  host = (parsed.hostname or "").lower()
  path = parsed.path
  if host == "youtu.be":
    parts = [p for p in path.split("/") if p]
    return parts[0] if parts else ""
  if "youtube.com" in host or "youtube-nocookie.com" in host:
    parts = [p for p in path.split("/") if p]
    for i, part in enumerate(parts):
      if part in ("watch", "embed", "shorts"):
        if i + 1 < len(parts):
          return parts[i + 1]
      if part.startswith("v="):
        return part[2:]
    for part in parts:
      if part.startswith("v="):
        return part[2:]
  return ""
def _get_track_stream_url_single(track):
  source = str((track or {}).get("source") or "soundcloud").lower()
  if source == "internet_archive":
    return get_internet_archive_stream_url(
      (track or {}).get("ia_identifier"), expected_track=track
    )
  if source == "audius":
    return get_audius_stream_url(
      (track or {}).get("audius_id"), expected_track=track
    )
  if source == "soundcloud":
    return get_soundcloud_stream_url(track)
  if source == "youtube":
    return get_youtube_stream_url(track)
  raise RuntimeError(f"Неизвестный источник аудио: {source}")
def _hydrate_stream_track(track):
  enriched = dict(track or {})
  if enriched.get("title") and enriched.get("title") != "Без названия":
    return enriched
  url = str(enriched.get("url") or "").strip()
  if not url:
    return enriched
  source = str(enriched.get("source") or "soundcloud").lower()
  try:
    if source == "internet_archive":
      identifier = str(enriched.get("ia_identifier") or "").strip()
      if not identifier:
        parsed = urlparse(url)
        parts = [part for part in parsed.path.split("/") if part]
        identifier = parts[1] if len(parts) >= 2 and parts[0] == "details" else ""
      payload = internet_archive_metadata(identifier)
      candidate = internet_archive_candidate(identifier, payload)
      if candidate:
        enriched.update(candidate)
        return enriched
    elif source == "audius":
      payload = audius_api_json("/resolve", {"url": url})
      raw = _audius_data_track(payload)
      candidate = audius_candidate(raw) if raw else None
      if candidate:
        enriched.update(candidate)
        return enriched
    elif source == "youtube":
      info = resolve_youtube_metadata(url)
      if info:
        enriched["title"] = str(info.get("title") or enriched.get("title") or "Без названия")[:180]
        enriched["uploader"] = str(
          info.get("uploader") or info.get("artist") or info.get("channel")
          or enriched.get("uploader") or "Неизвестен"
        )[:120]
        if info.get("duration"):
          enriched["duration"] = int(float(info["duration"]))
        enriched["thumbnail"] = best_thumbnail(info) or enriched.get("thumbnail", "")
    else:
      info = resolve_soundcloud_metadata(url)
      if info:
        enriched["title"] = str(info.get("title") or enriched.get("title") or "Без названия")[:180]
        enriched["uploader"] = str(
          info.get("uploader") or info.get("artist") or enriched.get("uploader") or "Неизвестен"
        )[:120]
        if info.get("duration"):
          enriched["duration"] = int(float(info["duration"]))
        enriched["thumbnail"] = best_soundcloud_thumbnail(info) or enriched.get("thumbnail", "")
  except Exception as e:
    print(f"Mini App: не удалось получить метаданные для резервного поиска: {e!r}")
  return enriched
def get_track_stream_url(track):
  enriched = _hydrate_stream_track(track)
  try:
    return _get_track_stream_url_single(enriched)
  except Exception as e:
    print(
      f"Mini App: не удалось получить именно выбранный трек "
      f"«{enriched.get('title', '')}» — {enriched.get('uploader', '')}: {e!r}"
    )
    raise RuntimeError(
      f"Не удалось воспроизвести выбранный трек «{enriched.get('title', 'Без названия')}» "
      f"— {enriched.get('uploader', 'Неизвестен')}». Другой трек вместо него не включён."
    ) from e
def prewarm_tracks_stream_urls(tracks, max_count=20):
  def _warm_one(item):
    if isinstance(item, dict) and item.get("url"):
      try:
        get_track_stream_url(item)
      except Exception as e:
        print(f"Предзагрузка аудио пропущена для {item.get('url')}: {e!r}")
  items = tracks[:max_count] if tracks else []
  if not items:
    return
  with ThreadPoolExecutor(max_workers=min(5, max(1, len(items)))) as executor:
    list(executor.map(_warm_one, items))
def handle_miniapp_stream(handler, query_params):
  auth_data = (query_params.get("auth") or [""])[0]
  user = validate_miniapp_request(handler, auth_data)
  if not user:
    return api_json(handler, 401, {"error": "Авторизация истекла. Закрой и снова открой приложение."})
  if not miniapp_is_subscribed(user["id"]):
    return api_json(handler, 403, {"error": "Сначала вступи в нашу группу."})
  raw_track = {
    "url": (query_params.get("url") or [""])[0],
    "title": (query_params.get("title") or [""])[0],
    "uploader": (query_params.get("artist") or [""])[0],
    "duration": (query_params.get("duration") or [""])[0],
    "source": (query_params.get("source") or [""])[0],
    "audius_id": (query_params.get("audius_id") or [""])[0],
    "ia_identifier": (query_params.get("ia_identifier") or [""])[0],
    "ia_file_name": (query_params.get("ia_file_name") or [""])[0],
    "license_url": (query_params.get("license_url") or [""])[0],
  }
  track = normalize_miniapp_track(raw_track)
  if not track:
    return api_json(handler, 400, {"error": "Некорректная ссылка на трек."})
  track = _hydrate_stream_track(track)
  try:
    direct_url = get_track_stream_url(track)
    handler._response_started = True
    handler.send_response(302)
    handler.send_header("Location", direct_url)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", "0")
    handler.end_headers()
  except Exception as e:
    print(f"Ошибка получения аудиопотока: {e!r}")
    api_json(handler, 502, {"error": "Не удалось получить аудио из доступных источников."})
def extract_soundcloud_description_lyrics(track_url):
  safe_track = normalize_miniapp_track({"url": track_url, "source": "soundcloud"})
  if not safe_track:
    return None
  try:
    info = resolve_soundcloud_metadata(safe_track["url"])
  except Exception as e:
    print(f"Не удалось прочитать описание трека SoundCloud: {e!r}")
    return None

  direct = str(info.get("lyrics") or "").strip()
  description = str(info.get("description") or "").strip()
  for raw, is_direct in ((direct, True), (description, False)):
    if not raw:
      continue
    text = re.sub(r"(?i)<br\s*/?>", "\n", raw)
    text = re.sub(r"(?i)</p\s*>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = unescape(text).replace("\r", "")
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.split("\n")]
    promo = re.compile(r"(?i)(подписывайтесь|телеграм|тгк|telegram|follow me|follow us|listen on|stream on|band\.link|vk\.com|instagram|ссылки|link in bio|pre-?save|booking|management|copyright|all rights reserved)")
    clean_lines = []
    for line in lines:
      line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
      line = re.sub(r"(?i)слушайте? на всех площадках:?|слушайте? везде:?", " ", line)
      line = re.sub(r"(?i)тгк:?|telegram:?|tg:?|follow me:?|follow us:?|listen on:?|stream on:?", " ", line)
      line = re.sub(r"(?i)https?://\S+|www\.\S+|t\.me/\S+|band\.link/\S+", " ", line)
      line = re.sub(r"\s+", " ", line).strip(" \t-:|•")
      if not line or promo.search(line):
        continue
      if re.fullmatch(r"(?:\[[^\]]+\]\s*){1,8}", line):
        continue
      clean_lines.append(line)
    lines = clean_lines
    if len(lines) == 1 and len(lines[0]) > 140:
      words = lines[0].split()
      lines = [" ".join(words[i:i + 8]) for i in range(0, len(words), 8)]
    text = "\n".join(lines).strip()
    if not text:
      continue

    # В первую очередь используем явно размеченный блок Lyrics / Текст песни.
    explicit = re.search(r"(?im)^(?:lyrics?|текст(?:\s+песни)?|слова)\s*:?\s*(.*)$", text)
    if explicit:
      body = explicit.group(1).strip()
      after = text[explicit.end():].strip()
      text = "\n".join(part for part in (body, after) if part)
      text = re.split(r"(?im)^\s*(?:credits?|follow|подписывайтесь|ссылки)\s*:?\s*$", text)[0].strip()
      if len(text) >= 20:
        return text[:12000]
      continue

    word_count = len(re.findall(r"[\w’'-]+", text, re.UNICODE))
    if is_direct and word_count >= 5:
      return text[:12000]

    # Описание без явной метки принимаем только после удаления рекламы и ссылок.
    if word_count >= 8 and len(lines) >= 1 and max(map(len, lines)) <= 220:
      return text[:12000]
  return None

def _is_soundcloud_url(track_url):
  try:
    host = (urlparse(str(track_url or "")).hostname or "").lower()
  except Exception:
    return False
  return host == "soundcloud.com" or host.endswith(".soundcloud.com")

# ---- Кэш текстов: первый запрос отвечает мгновенно из LRCLIB, а медленное
# описание SoundCloud (yt-dlp) догружается в фоне и подхватывается повторным запросом.
_LYRICS_CACHE = {}
_LYRICS_CACHE_TTL = 6 * 60 * 60
_LYRICS_CACHE_LIMIT = 4000
_LYRICS_PENDING = {}
_LYRICS_PENDING_LOCK = threading.Lock()

_LYRICS_CACHE_LOCK = threading.RLock()

def _lyrics_cache_get(key):
  now = time.time()
  with _LYRICS_CACHE_LOCK:
    entry = _LYRICS_CACHE.get(key)
    if not entry:
      return None
    timestamp, value = entry
    if now - timestamp > _LYRICS_CACHE_TTL:
      _LYRICS_CACHE.pop(key, None)
      return None
    return dict(value) if isinstance(value, dict) else value

def _lyrics_cache_set(key, value):
  with _LYRICS_CACHE_LOCK:
    _LYRICS_CACHE[key] = (time.time(), dict(value) if isinstance(value, dict) else value)
    if len(_LYRICS_CACHE) > _LYRICS_CACHE_LIMIT:
      for stale_key in list(_LYRICS_CACHE)[:len(_LYRICS_CACHE) - _LYRICS_CACHE_LIMIT]:
        _LYRICS_CACHE.pop(stale_key, None)
  return value

def _lyrics_cache_key(title, artist, duration, track_url):
  bucket = ""
  try:
    numeric = float(duration)
    if numeric > 0:
      bucket = str(int(numeric // 10) * 10)
  except (TypeError, ValueError):
    bucket = ""
  return f"{norm_text(title)}|{norm_text(artist)}|{bucket}|{track_url or ''}"[:400]

def _lyrics_api_payload(item=None, *, plain="", source="lrclib", alternatives=None, source_duration=None):
  item = item if isinstance(item, dict) else {}
  lrc = str(item.get("syncedLyrics") or "").strip()
  plain = str(plain or item.get("plainLyrics") or "").strip()
  if not plain and lrc:
    plain = _lrc_to_plain_text(lrc)
  parsed = parse_lrc_timestamps(lrc)
  try:
    record_id = int(item.get("id")) if item.get("id") is not None else None
  except (TypeError, ValueError):
    record_id = item.get("id")
  try:
    duration = float(item.get("duration")) if item.get("duration") else source_duration
  except (TypeError, ValueError):
    duration = source_duration
  return {
    "synced": bool(parsed),
    "lines": [{"t": round(float(at), 3), "text": text} for at, text in parsed],
    "plain": plain[:12000],
    "source": source,
    "id": record_id,
    "alternatives": list(alternatives or [])[:8],
    # Legacy keys retained while older clients/cached frontends roll forward.
    "lyrics": plain[:12000],
    "synced_lyrics": lrc[:12000] or None,
    "synced_duration": round(duration, 2) if duration else None,
    "format": "lrc" if parsed else "plain" if plain else "none",
  }

def _lrclib_alternative_summary(item):
  try:
    duration = round(float(item.get("duration")), 1) if item.get("duration") else None
  except (TypeError, ValueError):
    duration = None
  return {
    "id": item.get("id"),
    "artist": str(item.get("artistName") or "")[:120],
    "title": str(item.get("trackName") or "")[:180],
    "duration": duration,
  }

def _soundcloud_lyrics_payload(track_url):
  lyrics = None
  try:
    lyrics = extract_soundcloud_description_lyrics(track_url)
  except Exception as e:
    print(f"Не удалось получить текст из описания SoundCloud: {e!r}")
  if not lyrics:
    return None
  return _lyrics_api_payload(plain=lyrics[:12000], source="soundcloud")

def _schedule_soundcloud_lyrics(track_url, cache_key):
  """Запускает фоновый догруз описания, чтобы не тормозить первый ответ."""
  if not track_url or not _is_soundcloud_url(track_url):
    return
  with _LYRICS_PENDING_LOCK:
    if cache_key in _LYRICS_PENDING:
      return
    event = threading.Event()
    _LYRICS_PENDING[cache_key] = event
  def worker():
    try:
      payload = _soundcloud_lyrics_payload(track_url)
      if payload:
        _lyrics_cache_set(cache_key, payload)
    finally:
      with _LYRICS_PENDING_LOCK:
        _LYRICS_PENDING.pop(cache_key, None)
      event.set()
  threading.Thread(target=worker, daemon=True).start()

# ---- Полная транскрипция: если текста нет ни в LRCLIB, ни в других базах,
# качаем само аудио и распознаём вокал faster-whisper в авто-LRC. ----
_WHISPER_MODEL = None
_WHISPER_MODEL_LOCK = threading.Lock()
_TRANSCRIBE_SEMAPHORE = threading.BoundedSemaphore(1)
_TRANSCRIPTION_JOBS = {}
_TRANSCRIPTION_JOBS_LOCK = threading.Lock()
def _format_lrc_timestamp(seconds):
  total_centis = int(round(max(0.0, float(seconds)) * 100))
  minutes, remainder = divmod(total_centis, 6000)
  secs, centis = divmod(remainder, 100)
  return f"[{minutes:02d}:{secs:02d}.{centis:02d}]"
def _segment_field(segment, name, default=None):
  if isinstance(segment, dict):
    return segment.get(name, default)
  return getattr(segment, name, default)
def _segments_to_whisper_payload(segments, *, language=None, source_duration=None):
  lines = []
  plain_lines = []
  for segment in segments or []:
    text = " ".join(str(_segment_field(segment, "text", "") or "").split())
    if not text:
      continue
    try:
      start = float(_segment_field(segment, "start", 0) or 0)
    except (TypeError, ValueError):
      start = 0.0
    lines.append(f"{_format_lrc_timestamp(start)}{text}")
    plain_lines.append(text)
  if not lines:
    return None
  lrc = "\n".join(lines)
  payload = _lyrics_api_payload(
    {"syncedLyrics": lrc, "duration": source_duration},
    plain="\n".join(plain_lines),
    source="whisper",
  )
  payload["transcribed"] = True
  payload["language"] = language
  payload["segments_count"] = len(lines)
  return payload
def _get_whisper_model():
  global _WHISPER_MODEL
  if _WHISPER_MODEL is not None:
    return _WHISPER_MODEL
  with _WHISPER_MODEL_LOCK:
    if _WHISPER_MODEL is not None:
      return _WHISPER_MODEL
    try:
      from faster_whisper import WhisperModel
    except Exception as e:
      raise RuntimeError("faster-whisper не установлен на сервере (pip install faster-whisper)") from e
    _WHISPER_MODEL = WhisperModel(
      WHISPER_TRANSCRIBE_MODEL,
      device=WHISPER_TRANSCRIBE_DEVICE,
      compute_type=WHISPER_TRANSCRIBE_COMPUTE,
    )
    return _WHISPER_MODEL
def _transcribe_audio_file(audio_path):
  model = _get_whisper_model()
  segments_iter, info = model.transcribe(
    audio_path,
    beam_size=1,
    vad_filter=True,
    vad_parameters={"threshold": 0.35, "min_speech_duration_ms": 100, "min_silence_duration_ms": 300},
    condition_on_previous_text=False,
    word_timestamps=False,
  )
  segments = []
  for segment in segments_iter:
    segments.append({
      "start": float(getattr(segment, "start", 0) or 0),
      "end": float(getattr(segment, "end", 0) or 0),
      "text": str(getattr(segment, "text", "") or ""),
    })
  return segments, getattr(info, "language", None), getattr(info, "duration", None)
def _transcribe_track_payload(track, cache_key=None, progress_callback=None):
  """Скачивает трек и распознаёт его вокал целиком. None — нечего распознать."""
  workdir = None
  try:
    with download_slots:
      workdir = tempfile.mkdtemp(prefix="whisper_")
      if progress_callback:
        progress_callback("downloading")
      info, audio_filename, _thumb = prepare_track_with_fallback(track, workdir, "none")
    if progress_callback:
      progress_callback("transcribing")
    with _TRANSCRIBE_SEMAPHORE:
      segments, language, heard_duration = _transcribe_audio_file(audio_filename)
    source_duration = heard_duration or track.get("duration") or (info or {}).get("duration")
    payload = _segments_to_whisper_payload(segments, language=language, source_duration=source_duration)
    if payload and cache_key:
      _lyrics_cache_set(cache_key, payload)
      if cache_key.endswith("|whisper"):
        # Тот же текст отдаём и по обычному ключу, чтобы /api/lyrics подхватил его сразу
        _lyrics_cache_set(cache_key[:-len("|whisper")], payload)
    return payload
  finally:
    if workdir:
      shutil.rmtree(workdir, ignore_errors=True)
def _prune_transcription_jobs_locked(now):
  for job_id, job in list(_TRANSCRIPTION_JOBS.items()):
    if job.get("status") in ("done", "error") and now - float(job.get("updated_at", now) or now) > 3600:
      _TRANSCRIPTION_JOBS.pop(job_id, None)
  while len(_TRANSCRIPTION_JOBS) > 200:
    oldest_id = min(_TRANSCRIPTION_JOBS, key=lambda job_id: float(_TRANSCRIPTION_JOBS[job_id].get("created_at", now) or now))
    _TRANSCRIPTION_JOBS.pop(oldest_id, None)
def _update_transcription_job(job_id, **changes):
  with _TRANSCRIPTION_JOBS_LOCK:
    job = _TRANSCRIPTION_JOBS.get(job_id)
    if job is None:
      return
    job.update(changes)
    job["updated_at"] = time.time()
def _start_transcription_job(track, cache_key, owner_id):
  now = time.time()
  with _TRANSCRIPTION_JOBS_LOCK:
    _prune_transcription_jobs_locked(now)
    for existing_id, job in _TRANSCRIPTION_JOBS.items():
      if job.get("cache_key") == cache_key and job.get("status") in ("queued", "running"):
        return existing_id
    job_id = hashlib.md5(f"{cache_key}|{owner_id}|{now}|{random.random()}".encode("utf-8")).hexdigest()
    _TRANSCRIPTION_JOBS[job_id] = {
      "status": "queued", "stage": "queued", "owner_id": int(owner_id),
      "cache_key": cache_key, "result": None, "error": None,
      "created_at": now, "updated_at": now,
    }
  threading.Thread(target=_run_transcription_job, args=(job_id, track, cache_key), daemon=True).start()
  return job_id
def _run_transcription_job(job_id, track, cache_key):
  _update_transcription_job(job_id, status="running", stage="downloading")
  try:
    payload = _transcribe_track_payload(
      track, cache_key,
      progress_callback=lambda stage: _update_transcription_job(job_id, stage=stage),
    )
    if payload:
      _update_transcription_job(job_id, status="done", stage="done", result=payload, error=None)
    else:
      _update_transcription_job(
        job_id, status="error", stage="error",
        error="Не удалось распознать вокал в этом аудио — возможно, это инструментал или слишком шумная запись.",
      )
  except Exception as e:
    print(f"Ошибка транскрипции трека {track.get('url', '')}: {e!r}")
    error_text = "Не удалось распознать текст из аудио."
    reason = explain_error(e)
    if reason:
      error_text += " " + reason
    _update_transcription_job(job_id, status="error", stage="error", error=error_text)
def _get_transcription_job(job_id, owner_id):
  with _TRANSCRIPTION_JOBS_LOCK:
    job = _TRANSCRIPTION_JOBS.get(job_id)
    if job is None or int(job.get("owner_id", 0) or 0) != int(owner_id):
      return None
    return dict(job)
def handle_miniapp_transcription_status(handler, query_params):
  user = validate_miniapp_request(handler)
  if not user:
    return api_json(handler, 401, {"error": "Открой приложение через Telegram."})
  job_id = str((query_params.get("job_id") or [""])[0]).strip()[:64]
  job = _get_transcription_job(job_id, user["id"]) if job_id else None
  if not job:
    return api_json(handler, 404, {"error": "Задача распознавания не найдена или уже истекла. Запусти её ещё раз."})
  response = {"ok": True, "status": job.get("status"), "stage": job.get("stage")}
  if job.get("status") == "done":
    response["result"] = job.get("result")
  elif job.get("status") == "error":
    response["error"] = job.get("error") or "Не удалось распознать текст из аудио."
  return api_json(handler, 200, response)
def _lyrics_speed_metadata(title, actual_duration, reference_duration):
  title = str(title or "").casefold()
  mode = "normal"
  if re.search(r"\b(?:(?:(?:super|ultra|very)\s*)?slowed|daycore|slow\s*(?:\+|and)?\s*reverb|замедлен\w*)\b", title):
    mode = "slowed"
  elif re.search(r"\b(?:(?:sped|speed)[\s-]*up|nightcore|accelerated|ускорен\w*)\b", title):
    mode = "accelerated"
  factor = None
  try:
    actual = float(actual_duration)
    reference = float(reference_duration)
    if actual > 0 and reference > 0:
      ratio = actual / reference
      factor = round(reference / actual, 3)
      if mode == "normal" and ratio <= 0.94:
        mode = "accelerated"
      elif mode == "normal" and ratio >= 1.06:
        mode = "slowed"
  except (TypeError, ValueError):
    pass
  return mode, factor

def _align_lines_to_timed_lines(lyric_lines, whisper_lines):
  """Привязывает строки известного текста к сегментам Whisper по порядку.

  Возвращает (lines, confidence, matched) или None при низкой уверенности.
  Несовпавшие строки интерполируются по символам между якорями — так текст
  от LRCLIB перестаёт «раньше начинаться» на версиях с другим вступлением.
  """
  from difflib import SequenceMatcher
  lyrics = [" ".join(str(line or "").split()) for line in (lyric_lines or [])]
  lyrics = [line for line in lyrics if line]
  timed = []
  for item in whisper_lines or []:
    if not isinstance(item, dict):
      continue
    text = " ".join(str(item.get("text") or "").split())
    if not text:
      continue
    try:
      at = float(item.get("t", item.get("time", 0)) or 0)
    except (TypeError, ValueError):
      continue
    timed.append((at, text))
  if len(lyrics) < 2 or len(timed) < 2:
    return None
  lyric_norm = [norm_text(line) for line in lyrics]
  timed_norm = [norm_text(text) for _at, text in timed]
  def _pair_score(a, b):
    if not a or not b:
      return 0.0
    if a == b:
      return 1.0
    ratio = SequenceMatcher(None, a, b).ratio()
    a_tokens = set(a.split())
    b_tokens = set(b.split())
    union = a_tokens | b_tokens
    jaccard = len(a_tokens & b_tokens) / max(1, len(union))
    return 0.7 * ratio + 0.3 * jaccard
  anchors = {}
  pointer = 0
  for li, lnorm in enumerate(lyric_norm):
    best_idx = None
    best_score = 0.55
    for wi in range(pointer, min(len(timed), pointer + 6)):
      score = _pair_score(lnorm, timed_norm[wi])
      if score > best_score:
        best_score = score
        best_idx = wi
    if best_idx is not None:
      anchors[li] = timed[best_idx][0]
      pointer = best_idx + 1
  if not anchors:
    return None
  total_chars = sum(len(line) for line in lyric_norm) or 1
  matched_chars = sum(len(lyric_norm[li]) for li in anchors)
  confidence = matched_chars / total_chars
  if confidence < 0.35 or len(anchors) / max(1, len(lyrics)) < 0.3:
    return None
  char_lens = [len(line) for line in lyric_norm]
  times = [None] * len(lyrics)
  for li, at in anchors.items():
    times[li] = float(at)
  anchor_items = sorted(anchors.items())
  first_li, first_t = anchor_items[0]
  last_li, last_t = anchor_items[-1]
  sec_per_char = 0.04
  if len(anchor_items) >= 2 and last_t > first_t:
    span_chars = sum(char_lens[first_li:last_li]) or 1
    sec_per_char = (last_t - first_t) / span_chars
  sec_per_char = min(max(sec_per_char, 0.005), 0.12)
  acc = first_t
  for li in range(first_li - 1, -1, -1):
    acc = max(0.0, acc - char_lens[li] * sec_per_char - 0.1)
    times[li] = acc
  for (a_li, a_t), (b_li, b_t) in zip(anchor_items, anchor_items[1:]):
    span_chars = sum(char_lens[a_li:b_li]) or 1
    acc_chars = char_lens[a_li]
    for li in range(a_li + 1, b_li):
      times[li] = a_t + (b_t - a_t) * (acc_chars / span_chars)
      acc_chars += char_lens[li]
  acc = last_t
  for li in range(last_li + 1, len(lyrics)):
    acc += char_lens[li - 1] * sec_per_char
    times[li] = acc
  lines = []
  prev = 0.0
  for li, line in enumerate(lyrics):
    at = max(prev, float(times[li] or 0.0))
    lines.append({"time": round(at, 3), "text": line})
    prev = at
  return lines, round(confidence, 4), len(anchors)
def _align_text_with_whisper(track, text):
  """Фолбэк выравнивания без lyrics_aligner: те же сегменты, что для транскрипции."""
  lyric_lines = []
  for raw in str(text or "").replace("\r", "\n").split("\n"):
    line = LRC_STAMP_RE.sub("", raw).strip()
    if line:
      lyric_lines.append(line)
  if len(lyric_lines) < 2:
    return None
  cache_key = _lyrics_cache_key(
    track.get("title", ""), track.get("uploader", ""), track.get("duration"), track.get("url", "")
  ) + "|whisper"
  payload = _lyrics_cache_get(cache_key)
  if not payload:
    payload = _transcribe_track_payload(track, cache_key)
  if not payload:
    return None
  aligned = _align_lines_to_timed_lines(lyric_lines, payload.get("lines") or [])
  if not aligned:
    return None
  lines, confidence, matched = aligned
  print(f"[WHISPER-ALIGN] {track.get('url', '')}: matched={matched}/{len(lyric_lines)} confidence={confidence}")
  return {
    "lines": lines,
    "confidence": confidence,
    "matched": matched,
    "total_lines": len(lyric_lines),
    "source": "faster-whisper",
  }
def handle_miniapp_lyrics_align(handler, query_params):
  """Выравнивает текст по фактическому аудио; таймкоды учитывают speed-версии."""
  user = validate_miniapp_request(handler)
  if not user:
    return api_json(handler, 401, {"error": "Открой приложение через Telegram."})
  title = str((query_params.get("title") or [""])[0])[:200]
  artist = str((query_params.get("artist") or [""])[0])[:120]
  raw_url = str((query_params.get("url") or [""])[0])[:1000]
  text = str((query_params.get("text") or [""])[0])[:12000]
  duration = str((query_params.get("duration") or [""])[0])[:20]
  reference_duration = str((query_params.get("reference_duration") or [""])[0])[:20]
  safe_track = normalize_miniapp_track({
    "url": raw_url, "title": title, "uploader": artist, "duration": duration,
    "source": str((query_params.get("source") or [""])[0])[:32],
    "audius_id": str((query_params.get("audius_id") or [""])[0])[:100],
    "id": str((query_params.get("id") or [""])[0])[:100],
    "ia_identifier": str((query_params.get("ia_identifier") or [""])[0])[:120],
    "ia_file_name": str((query_params.get("ia_file_name") or [""])[0])[:240],
  })
  if not safe_track:
    return api_json(handler, 400, {"error": "Ссылка на аудио не поддерживается для синхронизации."})
  track_url = safe_track["url"]

  # Текст: либо переданный клиентом, либо достаём из базы.
  lyric_source = "client"
  if not text.strip():
    lyric_source = "database"
    plain, synced, _ = fetch_lyrics_detailed(title, artist, duration)
    text = plain or _lrc_to_plain_text(synced) or ""
  if not text.strip():
    return api_json(handler, 404, {"error": "Нет текста для выравнивания."})
  try:
    if lyrics_aligner is not None and lyrics_aligner.is_available():
      result = lyrics_aligner.run_alignment(track_url, text, duration)
    else:
      # Фолбэк: выравниваем по сегментам faster-whisper (модуля lyrics_aligner
      # на Render нет — без этого ручное «по голосу» всегда падало с 503).
      result = _align_text_with_whisper(safe_track, text)
  except Exception as e:
    print(f"Ошибка авто-выравнивания: {e!r}")
    return api_json(handler, 502, {"error": "Не удалось сопоставить текст с аудио."})
  if not result:
    return api_json(handler, 200, {"aligned": False, "reason": "low_confidence"})
  speed_mode, tempo_factor = _lyrics_speed_metadata(title, duration, reference_duration)
  try:
    reference_duration_value = float(reference_duration) if reference_duration else None
  except (TypeError, ValueError):
    reference_duration_value = None
  api_json(handler, 200, {
    "aligned": True,
    "lines": result["lines"],
    "confidence": result["confidence"],
    "matched": result["matched"],
    "total_lines": result["total_lines"],
    "source": result["source"],
    "lyrics_source": lyric_source,
    "speed_mode": speed_mode,
    "tempo_factor": tempo_factor,
    "reference_duration": reference_duration_value,
  })


def handle_miniapp_lyrics(handler, query_params):
  user = validate_miniapp_request(handler)
  if not user:
    return api_json(handler, 401, {"error": "Открой приложение через Telegram."})
  title = str((query_params.get("title") or [""])[0])[:200]
  artist = str((query_params.get("artist") or [""])[0])[:120]
  duration = str((query_params.get("duration") or [""])[0])[:20]
  audio_duration = (query_params.get("audio") or [""])[0].strip()
  ref_duration = duration
  if audio_duration:
    try:
      if float(audio_duration) > 0:
        ref_duration = audio_duration
    except (TypeError, ValueError):
      pass
  track_url = str((query_params.get("url") or [""])[0])[:1000]
  selected_id = str((query_params.get("id") or [""])[0]).strip()
  cache_key = _lyrics_cache_key(title, artist, ref_duration, track_url) + ("|id:" + selected_id if selected_id else "")
  raw_candidates = []
  cached = _lyrics_cache_get(cache_key)
  if cached:
    return api_json(handler, 200, cached)

  with _LYRICS_PENDING_LOCK:
    waiter = _LYRICS_PENDING.get(cache_key)
  if waiter is not None:
    waiter.wait(timeout=8)
    cached = _lyrics_cache_get(cache_key)
    if cached:
      return api_json(handler, 200, cached)

  if not selected_id and _is_soundcloud_url(track_url):
    soundcloud_cached = _lyrics_cache_get(cache_key + "|sc")
    if soundcloud_cached:
      return api_json(handler, 200, soundcloud_cached)
    soundcloud_payload = _soundcloud_lyrics_payload(track_url)
    if soundcloud_payload:
      _lyrics_cache_set(cache_key + "|sc", soundcloud_payload)
      _lyrics_cache_set(cache_key, soundcloud_payload)
      return api_json(handler, 200, soundcloud_payload)

  try:
    selected = None
    candidates = []
    raw_candidates = []
    base_payload = _lyrics_cache_get(_lyrics_cache_key(title, artist, ref_duration, track_url)) if selected_id else None
    if selected_id:
      # ID must belong to this track's candidate set; never let a caller use the
      # endpoint as an arbitrary LRCLIB lyrics proxy.
      if base_payload:
        allowed_ids = {str(base_payload.get("id"))} if base_payload.get("id") is not None else set()
        allowed_ids.update(
          str(item.get("id")) for item in base_payload.get("alternatives", [])
          if isinstance(item, dict) and item.get("id") is not None
        )
        try:
          target_duration = float(ref_duration)
        except (TypeError, ValueError):
          target_duration = 0.0
      else:
        candidates, target_duration = _lrclib_find_candidates(title, artist, ref_duration)
        if target_duration > 0:
          candidates = [item for item in candidates
                        if _duration_compatible_for_variant(item, target_duration, title, artist)]
        allowed_ids = {str(item.get("id")) for item in candidates if item.get("id") is not None}
      if selected_id not in allowed_ids:
        return api_json(handler, 404, {"error": "Эта версия текста больше не доступна."})
      selected = _lrclib_item_by_id(selected_id)
      if selected and not (selected.get("plainLyrics") or selected.get("syncedLyrics")):
        selected = None
      if selected and target_duration > 0 and not _duration_close(selected.get("duration"), target_duration, 3.0):
        selected = None
      if not selected:
        return api_json(handler, 404, {"error": "Выбранная версия не совпадает с длительностью трека."})
    else:
      candidates, target_duration = _lrclib_find_candidates(title, artist, ref_duration)
      raw_candidates = list(candidates)
      accepted = candidates
      if target_duration > 0:
        accepted = [item for item in candidates
                    if _duration_compatible_for_variant(item, target_duration, title, artist)]
      selected = accepted[0] if accepted else None
      # Предлагаем либо точную длительность, либо подходящий по названию и исполнителю speed-variant.
      if target_duration > 0:
        candidates = [item for item in candidates
                      if _duration_compatible_for_variant(item, target_duration, title, artist)]

    if selected_id and base_payload:
      alternatives = [dict(item) for item in base_payload.get("alternatives", []) if isinstance(item, dict)]
      previous_id = base_payload.get("id")
      if previous_id is not None:
        alternatives.append({
          "id": previous_id, "artist": artist, "title": title,
          "duration": base_payload.get("synced_duration"),
        })
      alternatives = [item for item in alternatives if str(item.get("id")) != str(selected_id)][:8]
    else:
      alternatives = [_lrclib_alternative_summary(item) for item in candidates
                      if item.get("id") is not None and (not selected or str(item.get("id")) != str(selected.get("id")))][:8]

    payload = None
    if selected:
      payload = _lyrics_api_payload(selected, source="lrclib", alternatives=alternatives)
    else:
      # Plain-текст лучшего совпадения LRCLIB показываем даже если длительность
      # версии не совпала с треком: текст появится (приблизительно, дальше его
      # подровняет авто-выравнивание), а не «не найден в базе».
      plain = None
      plain_source = "lyrics"
      if raw_candidates:
        best = raw_candidates[0]
        plain = (
          str(best.get("plainLyrics") or "").strip()
          or _lrc_to_plain_text(str(best.get("syncedLyrics") or ""))
        ).strip()[:12000] or None
        if plain:
          plain_source = "lrclib"
      if not plain:
        plain, plain_source = _fetch_plain_lyrics_parallel(title, artist)
      if not plain:
        plain = fetch_lyrics_lyricscom(title, artist)
      if plain:
        payload = _lyrics_api_payload(plain=plain, source=plain_source)
    if payload:
      print(f"[LYRICS] {payload.get('source')} {artist} - {title} | format={payload.get('format')} dur={ref_duration} url={track_url[:80]}")
      _lyrics_cache_set(cache_key, payload)
      if _is_soundcloud_url(track_url) and not selected_id:
        _schedule_soundcloud_lyrics(track_url, cache_key)
      return api_json(handler, 200, payload)
  except Exception as e:
    print(f"Ошибка поиска LRCLIB для Mini App: {e!r}")

  if _is_soundcloud_url(track_url) and not selected_id:
    _schedule_soundcloud_lyrics(track_url, cache_key + "|sc")
  payload = _lyrics_api_payload(
    plain=f"Текст песни «{_clean_lyrics_text(title)}» не найден в базе.", source="none"
  )
  # Пустой результат НЕ кэшируем: иначе на 6 часов текст «залипал» как отсутствующий,
  # даже когда фоновый парсинг описания SoundCloud или запрос с верной длительностью его находили.
  print(f"[LYRICS] не найден: {artist} - {title} | dur={ref_duration} candidates={len(raw_candidates or [])} url={track_url[:80]}")
  api_json(handler, 200, payload)

def download_track_for_miniapp(user_id, track, effect="none"):
  send_track(user_id, track, effect, status_msg_id=None, user_id=user_id)
def handle_miniapp_post(handler, path, payload):
  user = validate_miniapp_request(handler)
  if not user:
    return api_json(handler, 401, {"error": "Открой приложение через Telegram."})
  user_id = user["id"]
  settings = get_user_settings(user_id)
  if path == "/api/settings":
    try:
      count = int(payload.get("count", settings.get("search_limit", 10)))
    except (TypeError, ValueError):
      return api_json(handler, 400, {"error": "Некорректное количество треков."})
    max_possible = max_search_limit(user_id)
    if count < 5 or count > max_possible:
      return api_json(handler, 400, {"error": f"Лимит для вашего статуса: от 5 до {max_possible}."})
    theme = str(payload.get("theme", settings.get("theme", "default")))
    if theme not in ALL_THEMES:
      return api_json(handler, 400, {"error": "Неизвестная тема."})
    if theme != "default" and not is_user_vip(user_id):
      return api_json(handler, 403, {"error": "👑 Эта тема доступна только с VIP."})
    settings["search_limit"] = count
    settings["theme"] = theme
    request_save()
    return api_json(handler, 200, {"ok": True, "search_limit": count, "theme": theme})
  if path == "/api/invoice":
    plan = str(payload.get("plan", ""))
    days = {"week": 7, "month": 30}.get(plan)
    if not days:
      return api_json(handler, 400, {"error": "Неизвестный тариф."})
    info = VIP_PLANS[days]
    try:
      link = bot.create_invoice_link(
        title=info["title"],
        description=f"VIP подписка на {days} дн.: без обязательной подписки, до 50 треков, свой акцентный цвет, эффекты и темы.",
        payload=f"vip_{days}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=info["title"], amount=info["stars"])]
      )
      return api_json(handler, 200, {"ok": True, "invoice_url": link})
    except Exception as e:
      print(f"Ошибка создания счёта: {e}")
      return api_json(handler, 500, {"error": "Не удалось создать счёт. Купи VIP командой /vip в боте."})
  if path == "/api/gift-invoice":
    plan = str(payload.get("plan", ""))
    days = {"week": 7, "month": 30}.get(plan)
    if not days:
      return api_json(handler, 400, {"error": "Неизвестный тариф."})
    raw_recipient = str(payload.get("recipient_id", "")).strip()
    if raw_recipient.startswith("@"):
      recipient_id = _resolve_telegram_username(raw_recipient)
    elif raw_recipient.isdigit():
      recipient_id = int(raw_recipient)
    else:
      recipient_id = None
    recipient_id, error = _validate_gift_recipient(user_id, recipient_id) if recipient_id else (None, "Укажи числовой Telegram ID друга или его @username.")
    if error:
      return api_json(handler, 400, {"error": error})
    info = VIP_PLANS[days]
    try:
      link = bot.create_invoice_link(
        title=f"🎁 Подарок: {info['title']}",
        description=f"VIP в подарок на {days} дн. для пользователя {recipient_id}",
        payload=f"gift_{days}_{recipient_id}_{user_id}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=info["title"], amount=info["stars"])]
      )
      return api_json(handler, 200, {"ok": True, "invoice_url": link, "recipient_id": recipient_id, "days": days})
    except Exception as e:
      print(f"Ошибка создания подарочного счёта: {e}")
      return api_json(handler, 500, {"error": "Не удалось создать счёт. Подари VIP командой /giftvip в боте."})
  if path == "/api/favorite":
    track = normalize_miniapp_track(payload.get("track"))
    if not track:
      return api_json(handler, 400, {"error": "Некорректный трек."})
    favorites = settings.setdefault("favorites", [])
    existing = next((item for item in favorites if item.get("url") == track["url"]), None)
    if existing:
      favorites.remove(existing)
      saved = False
    else:
      favorites.insert(0, track)
      del favorites[100:]
      saved = True
      threading.Thread(target=prewarm_tracks_stream_urls, args=([track],), daemon=True).start()
    request_save()
    return api_json(handler, 200, {"ok": True, "saved": saved, "favorites": favorites})
  if path == "/api/playlist":
    action = payload.get("action")
    playlists = settings.setdefault("playlists", [])
    if action == "create":
      name = str(payload.get("name", "")).strip()[:40]
      if not name:
        return api_json(handler, 400, {"error": "Введи название плейлиста."})
      if any(p.get("name", "").casefold() == name.casefold() for p in playlists):
        return api_json(handler, 409, {"error": "Такой плейлист уже существует."})
      playlists.insert(0, {"id": str(int(time.time() * 1000)), "name": name, "tracks": []})
    elif action == "delete":
      playlist_id = str(payload.get("playlist_id", ""))
      settings["playlists"] = [p for p in playlists if str(p.get("id")) != playlist_id]
    elif action == "add_track":
      track = normalize_miniapp_track(payload.get("track"))
      if not track:
        return api_json(handler, 400, {"error": "Некорректный трек."})
      playlist_name = str(payload.get("playlist_name", "")).strip()[:40]
      if not playlist_name:
        return api_json(handler, 400, {"error": "Введи название плейлиста."})
      playlist = next((p for p in playlists if p.get("name", "").casefold() == playlist_name.casefold()), None)
      if not playlist:
        playlist = {"id": str(int(time.time() * 1000)), "name": playlist_name, "tracks": []}
        playlists.insert(0, playlist)
      if not any(item.get("url") == track["url"] for item in playlist.setdefault("tracks", [])):
        playlist["tracks"].insert(0, track)
    else:
      return api_json(handler, 400, {"error": "Неизвестное действие с плейлистом."})
    del settings["playlists"][100:]
    request_save()
    return api_json(handler, 200, {"ok": True, "playlists": settings["playlists"]})
  if path == "/api/lyrics/align":
    # POST-вариант выравнивания: текст длинных песен не влезает в GET-URL
    # (кириллица в percent-encoding превышает лимит длины адреса).
    track_obj = payload.get("track") if isinstance(payload.get("track"), dict) else {}
    flat_params = {
      "title": [str(track_obj.get("title") or payload.get("title") or "")[:200]],
      "artist": [str(track_obj.get("uploader") or track_obj.get("artist") or payload.get("artist") or "")[:120]],
      "url": [str(track_obj.get("url") or payload.get("url") or "")[:1000]],
      "text": [str(payload.get("text") or "")[:12000]],
      "duration": [str(track_obj.get("duration") if track_obj.get("duration") is not None else payload.get("duration") or "")[:20]],
      "reference_duration": [str(payload.get("reference_duration") or "")[:20]],
      "source": [str(track_obj.get("source") or payload.get("source") or "")[:32]],
      "audius_id": [str(track_obj.get("audius_id") or "")[:100]],
      "id": [str(track_obj.get("id") or "")[:100]],
      "ia_identifier": [str(track_obj.get("ia_identifier") or "")[:120]],
      "ia_file_name": [str(track_obj.get("ia_file_name") or "")[:240]],
    }
    return handle_miniapp_lyrics_align(handler, flat_params)
  if path == "/api/lyrics/transcribe":
    if not miniapp_is_subscribed(user_id):
      return api_json(handler, 403, {
        "error": "Сначала вступи в нашу группу (или купи VIP).",
        "subscription_required": True,
        "invite_url": INVITE_URL
      })
    raw_track = payload.get("track") if isinstance(payload.get("track"), dict) else {
      "url": payload.get("url", ""), "title": payload.get("title", ""),
      "uploader": payload.get("artist") or payload.get("uploader", ""),
      "duration": payload.get("duration"), "source": payload.get("source", ""),
    }
    track = normalize_miniapp_track(raw_track)
    if not track:
      return api_json(handler, 400, {"error": "Некорректный трек для распознавания текста."})
    try:
      track_duration = float(track.get("duration") or 0)
    except (TypeError, ValueError):
      track_duration = 0
    if track_duration > TRANSCRIBE_MAX_DURATION:
      return api_json(handler, 400, {"error": "Этот трек слишком длинный для распознавания текста из аудио. Попробуй трек покороче."})
    cache_key = _lyrics_cache_key(track["title"], track["uploader"], track.get("duration"), track["url"]) + "|whisper"
    cached = _lyrics_cache_get(cache_key)
    if cached:
      return api_json(handler, 200, {"ok": True, "status": "done", "job_id": None, "result": cached})
    job_id = _start_transcription_job(track, cache_key, user_id)
    return api_json(handler, 202, {"ok": True, "status": "running", "job_id": job_id})
  if path == "/api/download":
    if not miniapp_is_subscribed(user_id):
      return api_json(handler, 403, {
        "error": "Сначала вступи в нашу группу (или купи VIP).",
        "subscription_required": True,
        "invite_url": INVITE_URL
      })
    track = normalize_miniapp_track(payload.get("track"))
    if not track:
      return api_json(handler, 400, {"error": "Некорректный трек."})
    effect = str(payload.get("effect", "none"))
    if effect != "none" and effect not in VIP_EFFECTS:
      return api_json(handler, 400, {"error": "Неизвестный эффект."})
    if effect != "none" and not is_user_vip(user_id):
      return api_json(handler, 403, {"error": "👑 Аудио-эффекты доступны только с VIP подпиской!"})
    threading.Thread(target=download_track_for_miniapp, args=(user_id, track, effect), daemon=True).start()
    return api_json(handler, 202, {
      "ok": True,
      "message": "Отправляю трек в Telegram. Он появится в чате с ботом."
    })
  return api_json(handler, 404, {"error": "Неизвестный API-адрес."})
@bot.message_handler(content_types=['web_app_data'])
def handle_web_app_data(message):
  try:
    data = json.loads(message.web_app_data.data)
    if data.get("action") == "set_tracks_per_page":
      count = int(data.get("count", 10))
      user_id_str = str(message.from_user.id)
      if user_id_str not in user_settings:
        user_settings[user_id_str] = {}
      user_settings[user_id_str]["search_limit"] = max(5, min(max_search_limit(message.from_user.id), count))
      request_save()
      bot.send_message(message.chat.id, f"✅ Настройки успешно сохранены!\nВыдача: {user_settings[user_id_str]['search_limit']} треков на страницу.")
  except Exception as e:
    print(f"Ошибка при получении данных из Web App: {e}")
if __name__ == '__main__':
  print("🚀 Запуск бота...")
  print(f"📦 yt-dlp version: {YT_DLP_VERSION}")
  print("ℹ️ Для актуального парсинга TikTok используй yt-dlp 2026.11.23 или новее.")
  if os.environ.get("AUDD_API_TOKEN", "").strip():
    print("✅ AudD распознавание настроено.")
  else:
    print("⚠️ AudD отключён: добавь AUDD_API_TOKEN в переменные окружения.")
  try:
    bot.set_my_commands([
      telebot.types.BotCommand("app", "🎧 Открыть плеер"),
      telebot.types.BotCommand("vip", "👑 VIP подписка"),
      telebot.types.BotCommand("lyrics", "📜 Бесплатный текст песни"),
      telebot.types.BotCommand("transcribe", "🎤 Распознать текст из аудио"),
      telebot.types.BotCommand("giftvip", "🎁 Подарить VIP другу"),
      telebot.types.BotCommand("settings", "⚙️ Настройки поиска"),
      telebot.types.BotCommand("donate", "Поддержка разработчика")
    ])
    print("✅ Меню команд обновлено.")
  except Exception as e:
    print(f"⚠️ Не удалось обновить меню команд: {e}")
  while True:
    try:
      bot.remove_webhook()
      bot.infinity_polling(skip_pending=True, timeout=20, long_polling_timeout=10)
    except ApiTelegramException as e:
      if e.error_code == 409:
        print("⚠️ Конфликт сессий (409), повтор через 5 секунд...")
        time.sleep(5)
      else:
        print(f"❌ Ошибка Telegram API: {e}")
        time.sleep(5)
    except Exception as e:
      print(f"❌ Ошибка: {e}")
      time.sleep(5)
