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
from datetime import datetime, timedelta

# ============================================
# НАСТРОЙКИ
# ============================================

TOKEN = os.environ.get( '...')
GROQ_API_KEY = os.environ.get('...')
GEMINI_API_KEY = os.environ.get('...')
DATABASE_URL = os.environ.get('...') # Вставь сюда свою строку от MongoDB, если тестируешь локально

# Инициализация клиентов
bot = telebot.TeleBot(TOKEN)
groq_client = Groq(api_key=GROQ_API_KEY)
client_genai = genai.Client(api_key=GEMINI_API_KEY)
mongo_client = MongoClient(DATABASE_URL)
db = mongo_client['secret_bot_db']

# Коллекции БД
users_col = db['users']
subscriptions_col = db['subscriptions']
expenses_col = db['expenses']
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
incomes_col = db['incomes']

# Настройки Webhook для Render
WEBHOOK_URL_PATH = f"/{TOKEN}"
WEBHOOK_HOST = "0.0.0.0"
WEBHOOK_PORT = int(os.environ.get('PORT', 8080))

# Flask приложение
app = Flask(__name__)

# ============================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ БД
# ============================================

def ensure_user(user_id, username=None):
    users_col.update_one(
        {'user_id': user_id},
        {'$setOnInsert': {'user_id': user_id, 'username': username, 'created_at': datetime.now()}},
        upsert=True
    )

def get_user_subscription(user_id):
    return subscriptions_col.find_one({'user_id': user_id})

def is_user_active(user_id):
    sub = get_user_subscription(user_id)
    if not sub: return False
    today = datetime.now()
    # Проверка триала
    if not sub.get('trial_used') and sub.get('trial_end'):
        if today < sub['trial_end']: return True
    # Проверка платной подписки
    if sub.get('end_date'):
        if today < sub['end_date']: return True
    return False

def activate_trial(user_id):
    sub = get_user_subscription(user_id)
    if sub: return sub.get('trial_end')
    
    trial_end = datetime.now() + timedelta(days=30)
    subscriptions_col.insert_one({
        'user_id': user_id,
        'trial_used': False,
        'trial_end': trial_end,
        'subscription': None
    })
    return trial_end

# ============================================
# ЛОГИКА БОТА (Пример основных команд)
# ============================================

@bot.message_handler(commands=['start'])
def start_message(message):
    user_id = message.chat.id
    ensure_user(user_id, message.from_user.username)
    trial_end = activate_trial(user_id)
    
    text = f"""👋 *Привет! Я твой личный помощник.*

🎁 *Тебе доступен бесплатный триал до {trial_end.strftime('%d.%m.%Y')}!*

Я работаю на MongoDB + Render. Все твои данные надежно сохранены в облаке.

💰 *ДЕНЬГИ*
`500 кофе`

📝 *ДЕЛА*
`напомни через час позвонить маме`

⭐ *ПОДПИСКА*
Нажми кнопку ниже, чтобы узнать тарифы."""
    
    keyboard = types.ReplyKeyboardMarkup(resize_keyboard=True)
    keyboard.add(types.KeyboardButton("⭐ Подписка"))
    bot.send_message(user_id, text, parse_mode='Markdown', reply_markup=keyboard)

@bot.message_handler(func=lambda m: m.text == "⭐ Подписка")
def show_subscription(message):
    status = get_user_subscription(message.chat.id)
    if status and status.get('end_date'):
        bot.reply_to(message, f"✅ У вас активна подписка до {status['end_date'].strftime('%d.%m.%Y')}")
    else:
        bot.reply_to(message, "⏰ У вас пока нет активной подписки. Оформите её через меню!")

# Обработка расходов (пример)
@bot.message_handler(func=lambda m: m.text and not m.text.startswith('/') and not m.text.startswith('⭐'))
def handle_expense(message):
    if not is_user_active(message.chat.id):
        bot.reply_to(message, "Для записи расходов нужна активная подписка или триал.")
        return
        
    parts = message.text.split(maxsplit=1)
    if len(parts) == 2:
        try:
            amount = float(parts[0])
            category = parts[1]
            expenses_col.insert_one({
                'user_id': message.chat.id,
                'amount': amount,
                'category': category,
                'date': datetime.now()
            })
            bot.reply_to(message, f"✅ Записал: {amount}₽ на {category}")
        except ValueError:
            bot.reply_to(message, "Не понял формат. Напиши: `сумма категория`")

# ============================================
# WEBHOOK ОБРАБОТЧИК
# ============================================

@app.route(WEBHOOK_URL_PATH, methods=['POST'])
def webhook():
    if request.headers.get('content-type') == 'application/json':
        json_string = request.get_data().decode('utf-8')
        update = telebot.types.Update.de_json(json_string)
        bot.process_new_updates([update])
        return '', 200
    else:
        return 'Error', 403

@app.route('/')
def home():
    return "Secret Bot is running on Render + MongoDB!"

# ============================================
# ЗАПУСК
# ============================================

if __name__ == '__main__':
    # Удаляем старый вебхук
    try:
        bot.remove_webhook()
    except: pass
    
    # Устанавливаем новый вебхук
    # RENDER_EXTERNAL_HOSTNAME - переменная среды Render, которая содержит URL сайта
    hostname = os.environ.get('RENDER_EXTERNAL_HOSTNAME', 'localhost')
    webhook_url = f"https://{hostname}{WEBHOOK_URL_PATH}"
    
    print(f"Setting webhook to: {webhook_url}")
    bot.set_webhook(url=webhook_url)
    
    print("🚀 Bot started!")
    
    # Запускаем Flask сервер
    app.run(host=WEBHOOK_HOST, port=WEBHOOK_PORT)