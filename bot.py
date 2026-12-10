import os
import telebot
from telebot import types
from groq import Groq
from google import genai
import psycopg2
from psycopg2.extras import RealDictCursor
from flask import Flask, request
import threading
import time
import json
import requests
import re
import logging
import traceback
from datetime import datetime, timedelta

logging.basicConfig(level=logging.INFO)

# ============================================
# 1. НАСТРОЙКИ
# ============================================

TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN')
GROQ_API_KEY = os.environ.get('GROQ_API_KEY')
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY')
DATABASE_URL = os.environ.get('DATABASE_URL')
RENDER_URL = os.environ.get('RENDER_URL', 'https://my-bot-zzqq.onrender.com')

print(f"!!! DEBUG: TOKEN = '{TOKEN[:10]}...'")
print(f"!!! DEBUG: RENDER_URL = '{RENDER_URL}'")
print(f"!!! DEBUG: DATABASE_URL = '{DATABASE_URL[:30] if DATABASE_URL else 'EMPTY'}...'")

bot = telebot.TeleBot(TOKEN)
groq_client = Groq(api_key=GROQ_API_KEY)
client_genai = genai.Client(api_key=GEMINI_API_KEY)

# ============================================
# 2. ПОДКЛЮЧЕНИЕ К POSTGRESQL
# ============================================

def get_db():
    return psycopg2.connect(
        DATABASE_URL,
        cursor_factory=RealDictCursor,
        sslmode='require',
        connect_timeout=10
    )

def init_db():
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    username VARCHAR(255),
                    city VARCHAR(100) DEFAULT 'Moscow',
                    water_reminders BOOLEAN DEFAULT TRUE,
                    daily_report BOOLEAN DEFAULT TRUE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS subscriptions (
                    user_id BIGINT PRIMARY KEY REFERENCES users(user_id),
                    trial_used BOOLEAN DEFAULT FALSE,
                    trial_end TIMESTAMP,
                    plan VARCHAR(50),
                    plan_name VARCHAR(100),
                    end_date TIMESTAMP,
                    stars_paid INTEGER DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS expenses (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    amount DECIMAL(10, 2),
                    category VARCHAR(255),
                    date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS incomes (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    amount DECIMAL(10, 2),
                    category VARCHAR(255),
                    description TEXT,
                    date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS todos (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    text TEXT,
                    due_date TIMESTAMP,
                    completed BOOLEAN DEFAULT FALSE,
                    completed_at TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS reminders (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    text TEXT,
                    trigger_time TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS referrals (
                    id SERIAL PRIMARY KEY,
                    referrer_id BIGINT REFERENCES users(user_id),
                    referred_user_id BIGINT REFERENCES users(user_id) UNIQUE,
                    bonus_given BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS links (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    url TEXT,
                    title VARCHAR(255),
                    summary TEXT,
                    tags TEXT[],
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS warranties (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    item VARCHAR(255),
                    description TEXT,
                    purchase_date DATE,
                    warranty_end DATE,
                    warranty_months INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS inbox (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    content TEXT,
                    content_type VARCHAR(50),
                    tags TEXT[],
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS ideas (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    text TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS important_dates (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    name VARCHAR(255),
                    date VARCHAR(10),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS budgets (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    monthly_limit DECIMAL(10, 2),
                    month VARCHAR(7),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_id, month)
                );
                CREATE TABLE IF NOT EXISTS recurring_payments (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT REFERENCES users(user_id),
                    amount DECIMAL(10, 2),
                    category VARCHAR(255),
                    description TEXT,
                    day_of_month INTEGER,
                    last_added DATE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            conn.commit()
        conn.close()
        print("✅ База данных PostgreSQL инициализирована!")
    except Exception as e:
        print(f"❌ Ошибка инициализации БД: {e}")

init_db()

# ============================================
# 3. МОНЕТИЗАЦИЯ
# ============================================

PLANS = {
    '1_month': {'name': '1 месяц', 'stars': 50, 'days': 30, 'price_rub': 100, 'description': 'Подписка на 1 месяц со всеми AI-функциями'},
    '3_months': {'name': '3 месяца', 'stars': 140, 'days': 90, 'price_rub': 275, 'description': 'Подписка на 3 месяца (экономия 7%)'},
    '6_months': {'name': '6 месяцев', 'stars': 250, 'days': 180, 'price_rub': 500, 'description': 'Подписка на 6 месяцев (экономия 17%)'},
    '12_months': {'name': '12 месяцев', 'stars': 400, 'days': 365, 'price_rub': 800, 'description': 'Подписка на 1 год (экономия 33%)'}
}
TRIAL_DAYS = 30
REFERRAL_BONUS_DAYS = 30
PAID_ACTIONS = ['save_link', 'generate_dinner', 'add_warranty', 'plan_trip', 'get_ai_insights', 'save_inbox', 'export', 'search_expenses']

# ============================================
# 4. ФУНКЦИИ БД
# ============================================

def ensure_user(user_id, username=None):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, username) VALUES (%s, %s) ON CONFLICT (user_id) DO NOTHING",
                (user_id, username)
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка ensure_user: {e}")

def get_user_subscription(user_id):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM subscriptions WHERE user_id = %s", (user_id,))
            result = cur.fetchone()
        conn.close()
        return dict(result) if result else None
    except Exception as e:
        print(f"❌ Ошибка get_user_subscription: {e}")
        return None

def is_user_active(user_id):
    sub = get_user_subscription(user_id)
    if not sub:
        return False
    today = datetime.now()
    if not sub['trial_used'] and sub['trial_end'] and today < sub['trial_end']:
        return True
    if sub['end_date'] and today < sub['end_date']:
        return True
    return False

def activate_trial(user_id):
    sub = get_user_subscription(user_id)
    if sub and sub['trial_end']:
        return sub['trial_end']
    trial_end = datetime.now() + timedelta(days=TRIAL_DAYS)
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO subscriptions (user_id, trial_used, trial_end) VALUES (%s, FALSE, %s) ON CONFLICT (user_id) DO UPDATE SET trial_end = EXCLUDED.trial_end",
                (user_id, trial_end)
            )
            conn.commit()
        conn.close()
        return trial_end
    except Exception as e:
        print(f"❌ Ошибка activate_trial: {e}")
        return trial_end

def activate_subscription(user_id, plan_id, stars_paid):
    try:
        if plan_id not in PLANS:
            return None
        plan = PLANS[plan_id]
        sub = get_user_subscription(user_id)
        if sub and sub.get('end_date') and sub['end_date'] > datetime.now():
            new_end = sub['end_date'] + timedelta(days=plan['days'])
        else:
            new_end = datetime.now() + timedelta(days=plan['days'])
        
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO subscriptions (user_id, trial_used, plan, plan_name, end_date, stars_paid) 
                   VALUES (%s, TRUE, %s, %s, %s, %s)
                   ON CONFLICT (user_id) DO UPDATE SET 
                   trial_used = TRUE, plan = EXCLUDED.plan, plan_name = EXCLUDED.plan_name, 
                   end_date = EXCLUDED.end_date, stars_paid = EXCLUDED.stars_paid""",
                (user_id, plan_id, plan['name'], new_end, stars_paid)
            )
            conn.commit()
        conn.close()
        return new_end
    except Exception as e:
        print(f"❌ Ошибка activate_subscription: {e}")
        return None

def add_bonus_days(user_id, days, reason):
    try:
        sub = get_user_subscription(user_id)
        if sub and sub.get('end_date') and sub['end_date'] > datetime.now():
            new_end = sub['end_date'] + timedelta(days=days)
        else:
            new_end = datetime.now() + timedelta(days=days)
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO subscriptions (user_id, trial_used, plan, plan_name, end_date, stars_paid) 
                   VALUES (%s, TRUE, 'bonus', %s, %s, 0)
                   ON CONFLICT (user_id) DO UPDATE SET end_date = EXCLUDED.end_date, plan_name = EXCLUDED.plan_name""",
                (user_id, f'Бонус ({reason})', new_end)
            )
            conn.commit()
        conn.close()
        return new_end
    except Exception as e:
        print(f"❌ Ошибка add_bonus_days: {e}")
        return None

def process_referral(new_user_id, referrer_id):
    try:
        if new_user_id == referrer_id:
            return False, "Нельзя пригласить самого себя"
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM referrals WHERE referred_user_id = %s", (new_user_id,))
            if cur.fetchone():
                conn.close()
                return False, "Уже приглашен"
            cur.execute("UPDATE users SET username = username WHERE user_id = %s", (new_user_id,))
            cur.execute(
                "INSERT INTO referrals (referrer_id, referred_user_id, bonus_given) VALUES (%s, %s, TRUE)",
                (referrer_id, new_user_id)
            )
            cur.execute("SELECT COUNT(*) as cnt FROM referrals WHERE referrer_id = %s", (referrer_id,))
            ref_count = cur.fetchone()['cnt']
            conn.commit()
        conn.close()
        new_end = add_bonus_days(referrer_id, REFERRAL_BONUS_DAYS, f"Реферал #{ref_count}")
        return True, new_end
    except Exception as e:
        print(f"❌ Ошибка process_referral: {e}")
        return False, str(e)

def get_referral_link(user_id):
    try:
        bot_info = bot.get_me()
        return f"https://t.me/{bot_info.username}?start=ref_{user_id}"
    except Exception as e:
        print(f"❌ Ошибка get_referral_link: {e}")
        return "Ошибка"

def get_referral_stats(user_id):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) as cnt FROM referrals WHERE referrer_id = %s", (user_id,))
            count = cur.fetchone()['cnt']
        conn.close()
        return {'count': count, 'bonus_days': count * REFERRAL_BONUS_DAYS}
    except Exception as e:
        print(f"❌ Ошибка get_referral_stats: {e}")
        return {'count': 0, 'bonus_days': 0}

def add_expense(user_id, amount, category, date):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO expenses (user_id, amount, category, date) VALUES (%s, %s, %s, %s)",
                (user_id, amount, category, date)
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка add_expense: {e}")

def get_user_expenses(user_id, limit=20):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM expenses WHERE user_id = %s ORDER BY date DESC LIMIT %s",
                (user_id, limit)
            )
            results = cur.fetchall()
        conn.close()
        return [dict(r) for r in results]
    except Exception as e:
        print(f"❌ Ошибка get_user_expenses: {e}")
        return []

def add_todo(user_id, text, due_date=None):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO todos (user_id, text, due_date) VALUES (%s, %s, %s)",
                (user_id, text, due_date)
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка add_todo: {e}")

def get_user_todos(user_id):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM todos WHERE user_id = %s AND completed = FALSE",
                (user_id,)
            )
            results = cur.fetchall()
        conn.close()
        return [dict(r) for r in results]
    except Exception as e:
        print(f"❌ Ошибка get_user_todos: {e}")
        return []

def add_reminder(user_id, text, trigger_time):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO reminders (user_id, text, trigger_time) VALUES (%s, %s, %s)",
                (user_id, text, trigger_time)
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка add_reminder: {e}")

def get_expired_reminders():
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM reminders WHERE trigger_time <= %s",
                (datetime.now(),)
            )
            results = cur.fetchall()
        conn.close()
        return [dict(r) for r in results]
    except Exception as e:
        print(f"❌ Ошибка get_expired_reminders: {e}")
        return []

def delete_reminder(reminder_id):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM reminders WHERE id = %s", (reminder_id,))
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка delete_reminder: {e}")

def add_link(user_id, url, title, summary, tags):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO links (user_id, url, title, summary, tags) VALUES (%s, %s, %s, %s, %s)",
                (user_id, url, title, summary, tags)
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка add_link: {e}")

def get_user_links(user_id):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM links WHERE user_id = %s ORDER BY created_at DESC", (user_id,))
            results = cur.fetchall()
        conn.close()
        return [dict(r) for r in results]
    except Exception as e:
        print(f"❌ Ошибка get_user_links: {e}")
        return []

def add_warranty(user_id, item, description, purchase_date, warranty_end, warranty_months):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO warranties (user_id, item, description, purchase_date, warranty_end, warranty_months) VALUES (%s, %s, %s, %s, %s, %s)",
                (user_id, item, description, purchase_date, warranty_end, warranty_months)
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка add_warranty: {e}")

def get_user_warranties(user_id):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM warranties WHERE user_id = %s ORDER BY warranty_end", (user_id,))
            results = cur.fetchall()
        conn.close()
        return [dict(r) for r in results]
    except Exception as e:
        print(f"❌ Ошибка get_user_warranties: {e}")
        return []

def add_inbox(user_id, content, content_type, tags):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO inbox (user_id, content, content_type, tags) VALUES (%s, %s, %s, %s)",
                (user_id, content, content_type, tags)
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка add_inbox: {e}")

def get_user_inbox(user_id, limit=20):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM inbox WHERE user_id = %s ORDER BY created_at DESC LIMIT %s",
                (user_id, limit)
            )
            results = cur.fetchall()
        conn.close()
        return [dict(r) for r in results]
    except Exception as e:
        print(f"❌ Ошибка get_user_inbox: {e}")
        return []

def add_idea(user_id, text):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("INSERT INTO ideas (user_id, text) VALUES (%s, %s)", (user_id, text))
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка add_idea: {e}")

def get_user_ideas(user_id):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM ideas WHERE user_id = %s ORDER BY created_at DESC", (user_id,))
            results = cur.fetchall()
        conn.close()
        return [dict(r) for r in results]
    except Exception as e:
        print(f"❌ Ошибка get_user_ideas: {e}")
        return []

def add_important_date(user_id, name, date):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO important_dates (user_id, name, date) VALUES (%s, %s, %s)",
                (user_id, name, date)
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка add_important_date: {e}")

def get_user_important_dates(user_id):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM important_dates WHERE user_id = %s", (user_id,))
            results = cur.fetchall()
        conn.close()
        return [dict(r) for r in results]
    except Exception as e:
        print(f"❌ Ошибка get_user_important_dates: {e}")
        return []

def add_income(user_id, amount, category, description, date):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO incomes (user_id, amount, category, description, date) VALUES (%s, %s, %s, %s, %s)",
                (user_id, amount, category, description, date)
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"❌ Ошибка add_income: {e}")

def get_balance(user_id):
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                """SELECT COALESCE((SELECT SUM(amount) FROM incomes WHERE user_id = %s), 0) as income,
                          COALESCE((SELECT SUM(amount) FROM expenses WHERE user_id = %s), 0) as expense""",
                (user_id, user_id)
            )
            result = cur.fetchone()
        conn.close()
        return float(result['income'] - result['expense']) if result else 0
    except Exception as e:
        print(f"❌ Ошибка get_balance: {e}")
        return 0

# ============================================
# 5. AI ФУНКЦИИ
# ============================================

def recognize_receipt(file_id):
    try:
        file_info = bot.get_file(file_id)
        file_url = f'https://api.telegram.org/file/bot{TOKEN}/{file_info.file_path}'
        response = requests.get(file_url)
        if response.status_code != 200:
            return None
        prompt = """Проанализируй чек. Извлеки ВСЕ позиции с названиями и ценами.
Верни СТРОГО JSON: {"items": [{"name": "товар", "price": 100}], "total": 300}"""
        genai_response = client_genai.models.generate_content(
            model="gemini-1.5-flash",
            contents=[prompt, {"mime_type": "image/jpeg", "data": response.content}]
        )
        result_text = genai_response.text.strip().replace('```json', '').replace('```', '').strip()
        return json.loads(result_text).get('items', [])
    except Exception as e:
        print(f'❌ Ошибка чека: {e}')
        return None

def generate_link_summary(url, user_description=None):
    try:
        content = ""
        try:
            headers = {'User-Agent': 'Mozilla/5.0'}
            response = requests.get(url, headers=headers, timeout=10)
            if response.status_code == 200:
                html = response.text[:5000]
                title_match = re.search(r'<title>(.*?)</title>', html, re.IGNORECASE)
                if title_match:
                    content = f"Заголовок: {title_match.group(1)}\n"
                desc_match = re.search(r'<meta name="description" content="(.*?)"', html, re.IGNORECASE)
                if desc_match:
                    content += f"Описание: {desc_match.group(1)}\n"
        except:
            pass
        prompt = f"""Проанализируй ссылку и дай краткое описание на русском.
URL: {url}
{f'Описание пользователя: {user_description}' if user_description else ''}
{f'Содержимое: {content}' if content else ''}
Верни СТРОГО JSON: {{"title": "заголовок", "summary": "описание", "tags": ["тег1", "тег2"]}}"""
        genai_response = client_genai.models.generate_content(model="gemini-1.5-flash", contents=prompt)
        result_text = genai_response.text.strip().replace('```json', '').replace('```', '').strip()
        return json.loads(result_text)
    except Exception as e:
        print(f'❌ Ошибка ссылки: {e}')
        return {'title': url[:50], 'summary': 'Не удалось получить описание', 'tags': ['ссылка']}

def process_natural_language(user_message):
    try:
        system_prompt = f"""Ты — умный помощник. Определи действие и верни СТРОГО JSON.
Действия: add_expense (amount, category), add_income (amount, category), add_todo (text), add_reminder (text, trigger_time), add_idea (text), add_inbox (text), chat (text), unknown.
Время: {datetime.now().strftime('%Y-%m-%d %H:%M')}"""
        response = groq_client.chat.completions.create(
            model="qwen/qwen3.8-27b",
            messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_message}],
            temperature=0.2, max_tokens=200
        )
        result_text = response.choices[0].message.content.strip().replace('```json', '').replace('```', '').strip()
        return json.loads(result_text)
    except Exception as e:
        print(f"❌ Ошибка NLP: {e}")
        return {'action': 'unknown', 'message': 'Не понял'}

# ============================================
# 6. WEBHOOK
# ============================================

WEBHOOK_URL_PATH = f"/{TOKEN}"
WEBHOOK_HOST = "0.0.0.0"
WEBHOOK_PORT = int(os.environ.get('PORT', 8080))

app = Flask(__name__)

try:
    bot.remove_webhook()
    WEBHOOK_FULL_URL = f"{RENDER_URL}{WEBHOOK_URL_PATH}"
    bot.set_webhook(url=WEBHOOK_FULL_URL)
    info = bot.get_webhook_info()
    print(f"🎉 Вебхук установлен: {info.url}")
except Exception as e:
    print(f"❌ Ошибка вебхука: {e}")

# ============================================
# 7. HANDLERS
# ============================================

@bot.message_handler(commands=['start'])
def start_message(message):
    try:
        user_id = message.chat.id
        ensure_user(user_id, message.from_user.username)
        trial_end = activate_trial(user_id)
        
        referrer_id = None
        if message.text and ' ' in message.text:
            parts = message.text.split()
            if len(parts) > 1 and parts[1].startswith('ref_'):
                try:
                    referrer_id = int(parts[1].replace('ref_', ''))
                except:
                    pass
        
        referral_msg = ""
        if referrer_id:
            success, result = process_referral(user_id, referrer_id)
            if success:
                referral_msg = f"\n\n🎁 Тебя пригласил друг! +{REFERRAL_BONUS_DAYS} дней в подарок."
                try:
                    bot.send_message(referrer_id, f"🎉 Твой друг присоединился! +{REFERRAL_BONUS_DAYS} дней подписки.")
                except:
                    pass
        
        end_str = trial_end.strftime('%d.%m.%Y') if hasattr(trial_end, 'strftime') else str(trial_end)
        text = f"""👋 *Привет! Я твой AI-помощник.*
🎁 *Триал до {end_str}*{referral_msg}

💰 `500 кофе` — запись расхода
📸 Отправь фото чека — я распознаю покупки
📝 `напомни через час позвонить`
⭐ Нажми кнопку ниже для тарифов."""
        
        kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
        kb.add(types.KeyboardButton("⭐ Подписка"), types.KeyboardButton("📝 Мои дела"))
        kb.add(types.KeyboardButton("💰 Деньги"), types.KeyboardButton("🧰 Инструменты"))
        bot.send_message(user_id, text, parse_mode='Markdown', reply_markup=kb)
        print(f"✅ Ответ отправлен user_id={user_id}")
    except Exception as e:
        print(f"❌ Ошибка в start_message: {e}")
        traceback.print_exc()

@bot.message_handler(func=lambda m: m.text == "⭐ Подписка")
def show_subscription(message):
    try:
        status = get_user_subscription(message.chat.id)
        ref_stats = get_referral_stats(message.chat.id)
        
        if status and status.get('end_date'):
            end_str = status['end_date'].strftime('%d.%m.%Y') if hasattr(status['end_date'], 'strftime') else str(status['end_date'])
            header = f"✅ Подписка: {status.get('plan_name', 'активна')} до {end_str}"
        elif status and status.get('trial_end'):
            end_str = status['trial_end'].strftime('%d.%m.%Y') if hasattr(status['trial_end'], 'strftime') else str(status['trial_end'])
            header = f"🎁 Триал до {end_str}"
        else:
            header = "⏰ Подписка неактивна"
        
        ref_text = f"\n🎁 Приглашено друзей: {ref_stats['count']} (+{ref_stats['bonus_days']} дн)" if ref_stats['count'] > 0 else ""
        
        text = f"{header}{ref_text}\n\n💎 Тарифы:\n• 1 мес — 50⭐\n• 3 мес — 140⭐\n• 6 мес — 250⭐\n• 12 мес — 400⭐"
        
        kb = types.InlineKeyboardMarkup(row_width=1)
        kb.add(types.InlineKeyboardButton("🎁 Моя реферальная ссылка", callback_data="referral_link"))
        for pid, p in PLANS.items():
            kb.add(types.InlineKeyboardButton(f"{p['name']} — {p['stars']}⭐", callback_data=f"buy_{pid}"))
        
        bot.send_message(message.chat.id, text, reply_markup=kb)
    except Exception as e:
        print(f"❌ Ошибка в show_subscription: {e}")

@bot.callback_query_handler(func=lambda call: call.data.startswith('buy_'))
def handle_buy(call):
    try:
        plan_id = call.data.replace('buy_', '')
        plan = PLANS[plan_id]
        bot.send_invoice(
            call.message.chat.id, title=f"Подписка: {plan['name']}", description=plan['description'],
            payload=f"sub_{call.message.chat.id}_{plan_id}_{int(time.time())}",
            provider_token="", currency="XTR", prices=[types.LabeledPrice(label=plan['name'], amount=plan['stars'])]
        )
        bot.answer_callback_query(call.id, "💳 Переходим к оплате...")
    except Exception as e:
        print(f"❌ Ошибка в handle_buy: {e}")
        bot.answer_callback_query(call.id, f"❌ Ошибка: {str(e)[:50]}")

@bot.callback_query_handler(func=lambda call: call.data == 'referral_link')
def handle_referral(call):
    try:
        link = get_referral_link(call.message.chat.id)
        stats = get_referral_stats(call.message.chat.id)
        text = f"🎁 Твоя ссылка:\n`{link}`\n\n📊 Друзей: {stats['count']}\nБонусных дней: {stats['bonus_days']}"
        bot.send_message(call.message.chat.id, text, parse_mode='Markdown')
        bot.answer_callback_query(call.id, "Ссылка готова!")
    except Exception as e:
        print(f"❌ Ошибка в handle_referral: {e}")

@bot.pre_checkout_query_handler(func=lambda query: True)
def pre_checkout(query):
    bot.answer_pre_checkout_query(query.id, ok=True)

@bot.message_handler(content_types=['successful_payment'])
def successful_payment(message):
    try:
        payload = message.successful_payment.invoice_payload
        parts = payload.split('_')
        if len(parts) >= 3:
            user_id, plan_id, stars = int(parts[1]), parts[2], message.successful_payment.total_amount
            new_end = activate_subscription(user_id, plan_id, stars)
            end_str = new_end.strftime('%d.%m.%Y') if hasattr(new_end, 'strftime') else str(new_end)
            bot.send_message(user_id, f"✅ Оплата прошла! Подписка до {end_str}")
    except Exception as e:
        print(f"❌ Ошибка в successful_payment: {e}")

@bot.message_handler(func=lambda m: m.text == "📝 Мои дела")
def show_todos(message):
    try:
        todos = get_user_todos(message.chat.id)
        if not todos:
            return bot.reply_to(message, "📝 Список дел пуст!")
        text = "📝 *Мои дела:*\n\n" + '\n'.join([f"{i+1}. {t['text']}" for i, t in enumerate(todos)])
        bot.reply_to(message, text, parse_mode='Markdown')
    except Exception as e:
        print(f"❌ Ошибка в show_todos: {e}")

@bot.message_handler(func=lambda m: m.text == "💰 Деньги")
def show_money(message):
    try:
        balance = get_balance(message.chat.id)
        expenses = get_user_expenses(message.chat.id, 5)
        text = f"💰 *Баланс: {balance}₽*\n\n"
        if expenses:
            text += "Последние траты:\n" + '\n'.join([f"• {e['amount']}₽ - {e['category']}" for e in expenses])
        else:
            text += "Трат пока нет."
        bot.reply_to(message, text, parse_mode='Markdown')
    except Exception as e:
        print(f"❌ Ошибка в show_money: {e}")

@bot.message_handler(func=lambda m: m.text == "🧰 Инструменты")
def show_tools(message):
    try:
        text = """🧰 *Инструменты:*

🔖 Закладки — сохрани ссылку
🛡️ Гарантии — отслеживай гарантии
💭 Заметки — быстрые заметки
💡 Идеи — банк идей
🎂 Важные даты — напоминания о датах

Напиши мне, что нужно сделать!"""
        bot.reply_to(message, text, parse_mode='Markdown')
    except Exception as e:
        print(f"❌ Ошибка в show_tools: {e}")

@bot.message_handler(content_types=['photo'])
def handle_photo(message):
    try:
        if not is_user_active(message.chat.id):
            bot.reply_to(message, "Для распознавания чеков нужна подписка или триал.")
            return
        msg = bot.send_message(message.chat.id, "🧾 Анализирую чек...")
        items = recognize_receipt(message.photo[-1].file_id)
        if not items:
            bot.edit_message_text("❌ Не удалось распознать чек.", message.chat.id, msg.message_id)
            return
        total = sum(item['price'] for item in items)
        receipt_list = '\n'.join([f"{i+1}. {item['name']} — {item['price']}₽" for i, item in enumerate(items)])
        text = f"🧾 *Распознал чек:*\n\n{receipt_list}\n\n💰 *Итого: {total}₽*"
        bot.edit_message_text(text, message.chat.id, msg.message_id, parse_mode='Markdown')
        for item in items:
            add_expense(message.chat.id, float(item['price']), item['name'], datetime.now())
    except Exception as e:
        print(f"❌ Ошибка в handle_photo: {e}")

@bot.message_handler(func=lambda m: True)
def handle_text(message):
    try:
        if message.text in ["⭐ Подписка", "📝 Мои дела", "💰 Деньги", "🧰 Инструменты"]:
            return
        print(f"📥 Получен текст: '{message.text}' от user_id={message.chat.id}")
        if not is_user_active(message.chat.id):
            return bot.reply_to(message, "Нужна подписка или триал. Нажми ⭐ Подписка.")
        
        result = process_natural_language(message.text)
        action = result.get('action')
        print(f"🤖 AI распознал: {action}")
        
        if action == 'add_expense':
            amount = result.get('amount')
            category = result.get('category', 'Разное')
            if amount:
                add_expense(message.chat.id, float(amount), category, datetime.now())
                bot.reply_to(message, f"✅ Записал: {amount}₽ на {category}")
            else:
                bot.reply_to(message, "❌ Не понял сумму")
        elif action == 'add_todo':
            text = result.get('text')
            if text:
                add_todo(message.chat.id, text)
                bot.reply_to(message, f"📝 Добавил задачу: {text}")
        elif action == 'add_reminder':
            text = result.get('text')
            if text:
                trigger = datetime.now() + timedelta(hours=1)
                add_reminder(message.chat.id, text, trigger)
                bot.reply_to(message, f"⏰ Напомню через час: {text}")
        elif action == 'add_idea':
            text = result.get('text')
            if text:
                add_idea(message.chat.id, text)
                bot.reply_to(message, f"💡 Сохранил идею: {text}")
        elif action == 'add_inbox':
            text = result.get('text')
            if text:
                add_inbox(message.chat.id, text, 'text', [])
                bot.reply_to(message, f"💭 Сохранил заметку: {text}")
        elif action == 'chat':
            bot.reply_to(message, result.get('text', 'Не понял вопрос'))
        else:
            parts = message.text.split(maxsplit=1)
            if len(parts) == 2:
                try:
                    amount = float(parts[0])
                    category = parts[1]
                    add_expense(message.chat.id, amount, category, datetime.now())
                    bot.reply_to(message, f"✅ Записал: {amount}₽ на {category}")
                    return
                except:
                    pass
            bot.reply_to(message, "❌ Не понял. Попробуй: '100 кофе' или 'напомни через час позвонить'")
    except Exception as e:
        print(f"❌ Ошибка в handle_text: {e}")
        traceback.print_exc()

# ============================================
# 8. FLASK МАРШРУТЫ
# ============================================

@app.route(WEBHOOK_URL_PATH, methods=['POST'])
def webhook():
    try:
        if request.headers.get('content-type') == 'application/json':
            json_string = request.get_data().decode('utf-8')
            update = telebot.types.Update.de_json(json_string)
            bot.process_new_updates([update])
            return '', 200
        return 'Error', 403
    except Exception as e:
        print("!!! WEBHOOK ERROR >>>", e)
        traceback.print_exc()
        return '', 200

@app.route('/')
def home():
    return "Bot is running! 🚀"

@app.route('/health')
def health():
    return "OK", 200

# ============================================
# 9. ФОНОВЫЕ ЗАДАЧИ
# ============================================

def check_reminders_loop():
    while True:
        time.sleep(60)
        try:
            expired = get_expired_reminders()
            for r in expired:
                try:
                    bot.send_message(r['user_id'], f"⏰ Напоминание: {r['text']}")
                    delete_reminder(r['id'])
                except:
                    pass
        except Exception as e:
            print(f"Ошибка в check_reminders_loop: {e}")

# ============================================
# 10. ЗАПУСК
# ============================================

if __name__ == '__main__':
    print("🚀 Запуск бота...")
    threading.Thread(target=check_reminders_loop, daemon=True).start()
    app.run(host=WEBHOOK_HOST, port=WEBHOOK_PORT)