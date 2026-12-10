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

TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN')
print(f"!!! DEBUG: TOKEN РАВЕН -> '{TOKEN}' <- !!!")

bot = telebot.TeleBot(TOKEN)