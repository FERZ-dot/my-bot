import os
import telebot
from telebot import types
from groq import Groq
from google import genai
from pymongo import MongoClient
from flask import Flask, request
import threading
import time
import json
import requests
import re
import logging
import traceback
from datetime import datetime, timedelta

# Включаем логирование
logging.basicConfig(level=logging.INFO)

# ============================================
# 1. НАСТРОЙКИ И ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ
# ============================================

TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN')
GROQ_API_KEY = os.environ.get('GROQ_API_KEY')
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY')
DATABASE_URL = os.environ.get('DATABASE_URL')

RENDER_URL = os.environ.get('RENDER_URL', 'https://my-bot-zzqq.onrender.com')

print(f"!!! DEBUG: TOKEN = '{TOKEN[:10]}...'")
print(f"!!! DEBUG: RENDER_URL = '{RENDER_URL}'")
print(f"!!! DEBUG: DATABASE_URL = '{DATABASE_URL[:30] if DATABASE_URL else 'EMPTY'}...'")

# Инициализация клиентов
bot = telebot.TeleBot(TOKEN)
groq_client = Groq(api_key=GROQ_API_KEY)
client_genai = genai.Client(api_key=GEMINI_API_KEY)

# Обработчик ошибок для бота
def on_handler_error(exception):
    print("!!! HANDLER ERROR >>>", exception.exception)
    traceback.print_exception(
        type(exception.exception),
        exception.exception,
        exception.exception.__traceback__
    )

bot.exception_handler = on_handler_error

# ============================================
# 2. ПОДКЛЮЧЕНИЕ К MONGODB (Python 3.12)
# ============================================

print("🔄 Подключаюсь к MongoDB...")
try:
    mongo_client = MongoClient(
        DATABASE_URL,
        serverSelectionTimeoutMS=10000,
        connectTimeoutMS=10000,
        socketTimeoutMS=45000,
        maxPoolSize=10,
        retryWrites=True,
        w='majority'
    )
    # Проверяем подключение
    mongo_client.admin.command('ping')
    print("✅ MongoDB подключена успешно!")
except Exception as e:
    print(f"❌ Ошибка подключения к MongoDB: {e}")
    # Запасной вариант с отключением SSL проверки
    try:
        import ssl
        mongo_client = MongoClient(
            DATABASE_URL,
            serverSelectionTimeoutMS=10000,
            connectTimeoutMS=10000,
            socketTimeoutMS=45000,
            tls=True,
            tlsAllowInvalidCertificates=True,
            tlsAllowInvalidHostnames=True,
            ssl_cert_reqs=ssl.CERT_NONE
        )
        mongo_client.admin.command('ping')
        print("✅ MongoDB подключена через запасной вариант!")
    except Exception as e2:
        print(f"❌ Запасной вариант тоже не работает: {e2}")

db = mongo_client['secret_bot_db']

# Коллекции MongoDB
users_col = db['users']
subscriptions_col = db['subscriptions']
expenses_col = db['expenses']
incomes_col = db['incomes']
todos_col = db['todos']
reminders_col = db['reminders']
referrals_col = db['referrals']
links_col = db['links']
warranties_col = db['warranties']
inbox_col = db['inbox']
ideas_col = db['ideas']
important_dates_col = db['important_dates']
budgets_col = db['budgets']
recurring_col = db['recurring']
payments_col = db['payment_history']

# Настройки Webhook
WEBHOOK_URL_PATH = f"/{TOKEN}"
WEBHOOK_HOST = "0.0.0.0"
WEBHOOK_PORT = int(os.environ.get('PORT', 8080))

# Flask приложение
app = Flask(__name__)

# Константы монетизации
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
# 3. УСТАНОВКА WEBHOOK
# ============================================

try:
    print("🔄 Удаляю старый вебхук...")
    bot.remove_webhook()
    print("✅ Старый вебхук удален")
except Exception as e:
    print(f"⚠️ Ошибка удаления вебхука: {e}")

WEBHOOK_FULL_URL = f"{RENDER_URL}{WEBHOOK_URL_PATH}"
print(f"🔗 Устанавливаю вебхук на: {WEBHOOK_FULL_URL}")

try:
    bot.set_webhook(url=WEBHOOK_FULL_URL)
    info = bot.get_webhook_info()
    print(f"📡 Telegram подтвердил URL: {info.url}")
    if info.url == "":
        print("❌ ВНИМАНИЕ: Telegram вернул пустой URL!")
    else:
        print("🎉 Вебхук успешно зарегистрирован!")
except Exception as e:
    print(f"❌ Ошибка установки вебхука: {e}")

# ============================================
# 4. ФУНКЦИИ РАБОТЫ С БАЗОЙ ДАННЫХ
# ============================================

def ensure_user(user_id, username=None):
    try:
        users_col.update_one(
            {'user_id': user_id},
            {'$setOnInsert': {'user_id': user_id, 'username': username, 'created_at': datetime.now()}},
            upsert=True
        )
    except Exception as e:
        print(f"❌ Ошибка ensure_user: {e}")

def get_user_subscription(user_id):
    try:
        return subscriptions_col.find_one({'user_id': user_id})
    except Exception as e:
        print(f"❌ Ошибка get_user_subscription: {e}")
        return None

def is_user_active(user_id):
    try:
        sub = get_user_subscription(user_id)
        if not sub: return False
        today = datetime.now()
        if not sub.get('trial_used') and sub.get('trial_end') and today < sub['trial_end']: return True
        if sub.get('end_date') and today < sub['end_date']: return True
        return False
    except Exception as e:
        print(f"❌ Ошибка is_user_active: {e}")
        return False

def activate_trial(user_id):
    try:
        sub = get_user_subscription(user_id)
        if sub:
            return sub.get('trial_end')
        trial_end = datetime.now() + timedelta(days=TRIAL_DAYS)
        subscriptions_col.insert_one({
            'user_id': user_id,
            'trial_used': False,
            'trial_end': trial_end,
            'subscription': None
        })
        return trial_end
    except Exception as e:
        print(f"❌ Ошибка activate_trial: {e}")
        return datetime.now() + timedelta(days=TRIAL_DAYS)

def activate_subscription(user_id, plan_id, stars_paid):
    try:
        if plan_id not in PLANS: return None
        plan = PLANS[plan_id]
        sub = get_user_subscription(user_id)
        new_end = (sub['end_date'] if sub and sub.get('end_date') and sub['end_date'] > datetime.now() else datetime.now()) + timedelta(days=plan['days'])
        
        subscriptions_col.update_one(
            {'user_id': user_id},
            {'$set': {'trial_used': True, 'subscription': {'plan': plan_id, 'plan_name': plan['name'], 'end_date': new_end, 'stars_paid': stars_paid}}},
            upsert=True
        )
        payments_col.insert_one({
            'user_id': user_id,
            'plan': plan_id,
            'plan_name': plan['name'],
            'stars': stars_paid,
            'date': datetime.now()
        })
        return new_end
    except Exception as e:
        print(f"❌ Ошибка activate_subscription: {e}")
        return None

def add_bonus_days(user_id, days, reason):
    try:
        sub = get_user_subscription(user_id)
        new_end = (sub['end_date'] if sub and sub.get('end_date') and sub['end_date'] > datetime.now() else datetime.now()) + timedelta(days=days)
        subscriptions_col.update_one(
            {'user_id': user_id},
            {'$set': {'trial_used': True, 'subscription': {'plan': 'bonus', 'plan_name': f'Бонус ({reason})', 'end_date': new_end, 'stars_paid': 0}}},
            upsert=True
        )
        payments_col.insert_one({
            'user_id': user_id,
            'plan': 'bonus',
            'plan_name': f'Бонус: {reason}',
            'bonus_days': days,
            'date': datetime.now()
        })
        return new_end
    except Exception as e:
        print(f"❌ Ошибка add_bonus_days: {e}")
        return None

def process_referral(new_user_id, referrer_id):
    try:
        if new_user_id == referrer_id: return False, "Нельзя пригласить самого себя"
        if referrals_col.find_one({'referred_user_id': new_user_id}): return False, "Уже приглашен"
        
        users_col.update_one({'user_id': new_user_id}, {'$set': {'referrer_id': referrer_id}})
        referrals_col.insert_one({
            'referrer_id': referrer_id,
            'referred_user_id': new_user_id,
            'bonus_given': True,
            'date': datetime.now()
        })
        
        ref_count = referrals_col.count_documents({'referrer_id': referrer_id})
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
        return "Ошибка получения ссылки"

def get_referral_stats(user_id):
    try:
        count = referrals_col.count_documents({'referrer_id': user_id})
        return {'count': count, 'bonus_days': count * REFERRAL_BONUS_DAYS}
    except Exception as e:
        print(f"❌ Ошибка get_referral_stats: {e}")
        return {'count': 0, 'bonus_days': 0}

def add_expense(user_id, amount, category, date):
    try:
        expenses_col.insert_one({'user_id': user_id, 'amount': amount, 'category': category, 'date': date})
    except Exception as e:
        print(f"❌ Ошибка add_expense: {e}")

def get_user_expenses(user_id, limit=20):
    try:
        return list(expenses_col.find({'user_id': user_id}).sort('date', -1).limit(limit))
    except Exception as e:
        print(f"❌ Ошибка get_user_expenses: {e}")
        return []

def add_todo(user_id, text, due_date=None):
    try:
        todos_col.insert_one({
            'user_id': user_id,
            'text': text,
            'due_date': due_date,
            'completed': False,
            'created_at': datetime.now()
        })
    except Exception as e:
        print(f"❌ Ошибка add_todo: {e}")

def get_user_todos(user_id):
    try:
        return list(todos_col.find({'user_id': user_id, 'completed': False}))
    except Exception as e:
        print(f"❌ Ошибка get_user_todos: {e}")
        return []

def add_reminder(user_id, text, trigger_time):
    try:
        reminders_col.insert_one({
            'user_id': user_id,
            'text': text,
            'trigger_time': trigger_time
        })
    except Exception as e:
        print(f"❌ Ошибка add_reminder: {e}")

def get_expired_reminders():
    try:
        return list(reminders_col.find({'trigger_time': {'$lte': datetime.now()}}))
    except Exception as e:
        print(f"❌ Ошибка get_expired_reminders: {e}")
        return []

def delete_reminder(reminder_id):
    try:
        reminders_col.delete_one({'_id': reminder_id})
    except Exception as e:
        print(f"❌ Ошибка delete_reminder: {e}")

# ============================================
# 5. AI ФУНКЦИИ
# ============================================

def recognize_receipt(file_id):
    try:
        file_info = bot.get_file(file_id)
        file_url = f'https://api.telegram.org/file/bot{TOKEN}/{file_info.file_path}'
        response = requests.get(file_url)
        if response.status_code != 200: return None
        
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

def process_natural_language(user_message):
    try:
        system_prompt = f"""Ты — умный помощник. Определи действие и верни СТРОГО JSON.
Действия: add_expense (amount, category), add_todo (text, due_date), add_reminder (time, text), chat (text), unknown.
Время: {datetime.now().strftime('%Y-%m-%d %H:%M')}"""
        
        response = groq_client.chat.completions.create(
            model="qwen/qwen3.8-27b",
            messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_message}],
            temperature=0.2, max_tokens=200
        )
        result_text = response.choices[0].message.content.strip().replace('```json', '').replace('```', '').strip()
        return json.loads(result_text)
    except Exception as e:
        print(f"❌ Ошибка process_natural_language: {e}")
        return {'action': 'unknown', 'message': 'Не понял'}

# ============================================
# 6. TELEGRAM HANDLERS
# ============================================

@bot.message_handler(commands=['start'])
def start_message(message):
    try:
        print(f"📥 Получен /start от user_id={message.chat.id}")
        user_id = message.chat.id
        ensure_user(user_id, message.from_user.username)
        trial_end = activate_trial(user_id)
        
        if not trial_end:
            trial_end = datetime.now() + timedelta(days=TRIAL_DAYS)
        
        print(f"✅ trial_end={trial_end}")
        
        referrer_id = None
        if message.text and ' ' in message.text:
            parts = message.text.split()
            if len(parts) > 1 and parts[1].startswith('ref_'):
                try: referrer_id = int(parts[1].replace('ref_', ''))
                except: pass

        referral_msg = ""
        if referrer_id:
            success, result = process_referral(user_id, referrer_id)
            if success:
                referral_msg = f"\n\n🎁 Тебя пригласил друг! Тебе доступен триал."
                try:
                    bot.send_message(referrer_id, f"🎉 Твой друг присоединился! +{REFERRAL_BONUS_DAYS} дней подписки.")
                except: pass

        text = f"""👋 *Привет! Я твой AI-помощник.*
🎁 *Триал до {trial_end.strftime('%d.%m.%Y')}*{referral_msg}

💰 `500 кофе` — запись расхода
📸 *Отправь фото чека* — я распознаю покупки и найду гарантии!
📝 `напомни через час позвонить`
⭐ Нажми кнопку ниже для тарифов."""
        
        kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
        kb.add(types.KeyboardButton("⭐ Подписка"), types.KeyboardButton("📝 Мои дела"))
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
        
        if status and status.get('subscription'):
            header = f"✅ Подписка: {status['subscription']['plan_name']} до {status['end_date'].strftime('%d.%m.%Y')}"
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
        traceback.print_exc()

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
            bot.send_message(user_id, f"✅ Оплата прошла! Подписка до {new_end.strftime('%d.%m.%Y')}")
    except Exception as e:
        print(f"❌ Ошибка в successful_payment: {e}")

@bot.message_handler(content_types=['photo'])
def handle_photo(message):
    try:
        if not is_user_active(message.chat.id):
            bot.reply_to(message, "Для распознавания чеков нужна активная подписка или триал. Нажми ⭐ Подписка.")
            return
        
        msg = bot.send_message(message.chat.id, "🧾 Анализирую чек...")
        items = recognize_receipt(message.photo[-1].file_id)
        
        if not items:
            bot.edit_message_text("❌ Не удалось распознать чек. Попробуй сделать фото четче.", message.chat.id, msg.message_id)
            return
        
        total = sum(item['price'] for item in items)
        receipt_list = '\n'.join([f"{i+1}. {item['name']} — {item['price']}₽" for i, item in enumerate(items)])
        
        if not hasattr(bot, 'pending_receipts'): bot.pending_receipts = {}
        bot.pending_receipts[message.chat.id] = {'items': items, 'total': total, 'date': message.date}
        
        kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
        kb.add(types.KeyboardButton("✅ Записать все"), types.KeyboardButton("❌ Отменить"))
        
        bot.edit_message_text(f"🧾 *Распознал чек:*\n\n{receipt_list}\n\n💰 *Итого: {total}₽*\n\nЗаписать?", message.chat.id, msg.message_id, parse_mode='Markdown', reply_markup=kb)
    except Exception as e:
        print(f"❌ Ошибка в handle_photo: {e}")
        traceback.print_exc()

@bot.message_handler(func=lambda m: m.text == "✅ Записать все")
def confirm_receipt(message):
    try:
        if not hasattr(bot, 'pending_receipts') or message.chat.id not in bot.pending_receipts: return
        data = bot.pending_receipts[message.chat.id]
        for item in data['items']:
            add_expense(message.chat.id, float(item['price']), "Продукты/Покупки", datetime.fromtimestamp(data['date']))
        del bot.pending_receipts[message.chat.id]
        bot.send_message(message.chat.id, f"✅ Записано {len(data['items'])} покупок на {data['total']}₽", reply_markup=types.ReplyKeyboardRemove())
    except Exception as e:
        print(f"❌ Ошибка в confirm_receipt: {e}")

@bot.message_handler(func=lambda m: m.text == "❌ Отменить")
def cancel_receipt(message):
    try:
        if hasattr(bot, 'pending_receipts') and message.chat.id in bot.pending_receipts:
            del bot.pending_receipts[message.chat.id]
        bot.send_message(message.chat.id, "❌ Чек не записан", reply_markup=types.ReplyKeyboardRemove())
    except Exception as e:
        print(f"❌ Ошибка в cancel_receipt: {e}")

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

@bot.message_handler(func=lambda m: True)
def handle_text(message):
    try:
        if message.text in ["✅ Записать все", "❌ Отменить", "⭐ Подписка", "📝 Мои дела"]: return
        
        print(f"📥 Получен текст: '{message.text}' от user_id={message.chat.id}")
        
        if not is_user_active(message.chat.id):
            return bot.reply_to(message, "Для использования AI-функций нужна подписка или триал. Нажми ⭐ Подписка.")
        
        result = process_natural_language(message.text)
        action = result.get('action')
        
        print(f"🤖 AI распознал: {action}")
        
        if action == 'add_expense':
            add_expense(message.chat.id, result.get('amount'), result.get('category'), datetime.now())
            bot.reply_to(message, f"✅ Записал: {result.get('amount')}₽ на {result.get('category')}")
        elif action == 'add_todo':
            add_todo(message.chat.id, result.get('text'))
            bot.reply_to(message, f"📝 Добавил задачу: {result.get('text')}")
        elif action == 'chat':
            bot.reply_to(message, result.get('text', 'Не понял вопрос'))
        else:
            bot.reply_to(message, "❌ Не понял команду. Попробуй: '100 кофе' или 'напомни через час'")
    except Exception as e:
        print(f"❌ Ошибка в handle_text: {e}")
        traceback.print_exc()

# ============================================
# 7. ФОНОВЫЕ ЗАДАЧИ
# ============================================

def check_reminders_loop():
    while True:
        time.sleep(60)
        try:
            expired = get_expired_reminders()
            for r in expired:
                try:
                    bot.send_message(r['user_id'], f"⏰ Напоминание: {r['text']}")
                    delete_reminder(r['_id'])
                except: pass
        except Exception as e:
            print(f"Ошибка в check_reminders_loop: {e}")

# ============================================
# 8. FLASK МАРШРУТЫ (WEBHOOK)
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
    return f"Secret Bot is running! 🚀<br>Webhook: {WEBHOOK_FULL_URL}"

@app.route('/health')
def health():
    return "OK", 200

# ============================================
# 9. ЛОКАЛЬНЫЙ ЗАПУСК
# ============================================

if __name__ == '__main__':
    print("🚀 Локальный запуск бота...")
    print(f"🔗 Webhook: {WEBHOOK_FULL_URL}")
    
    threading.Thread(target=check_reminders_loop, daemon=True).start()
    app.run(host=WEBHOOK_HOST, port=WEBHOOK_PORT)