import os
import json
import re
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Optional
from dotenv import load_dotenv
from loguru import logger
# FastAPI
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import uvicorn
# Telegram Bot
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import Message
import asyncio
# LLM
from g4f.client import Client
from g4f.Provider import PollinationsAI

# КОНФИГУРАЦИЯ
load_dotenv()

class Config:
    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
    API_HOST = os.getenv("API_HOST", "0.0.0.0")  # Изменил на 0.0.0.0 для Docker
    API_PORT = int(os.getenv("API_PORT", "8000"))
    API_KEY = os.getenv("API_KEY", "secret_key_12345")
    
    MAX_HISTORY_LENGTH = int(os.getenv("MAX_HISTORY_LENGTH", "10"))
    
    # Пути к файлам
    BASE_DIR = Path(__file__).parent
    DATA_DIR = BASE_DIR / "data"
    FAQ_PATH = DATA_DIR / "faq.json"
    HISTORY_PATH = DATA_DIR / "history.json"
    
    @classmethod
    def init(cls):
        cls.DATA_DIR.mkdir(exist_ok=True)
        logger.info("Конфигурация загружена")

Config.init()

# МОДЕЛИ ДАННЫХ (Pydantic)
class MessageRequest(BaseModel):
    user_id: int
    text: str

class MessageResponse(BaseModel):
    response: str
    escalate: bool
    emotion: Optional[Dict] = None
    source: str  

# FAQ СЕРВИС
class FAQService:
    def __init__(self):
        self.faqs = []
        self.load_faqs()
    
    def load_faqs(self):
        try:
            if Config.FAQ_PATH.exists():
                with open(Config.FAQ_PATH, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self.faqs = data.get('faqs', [])
                logger.info(f"📚 Загружено {len(self.faqs)} FAQ записей")
            else:
                logger.warning("⚠️ FAQ файл не найден")
                self.faqs = []
        except Exception as e:
            logger.error(f"❌ Ошибка загрузки FAQ: {e}")
            self.faqs = []
    
    def search(self, query: str) -> Optional[Dict]:
        query_lower = query.lower().strip()
        
        for faq in self.faqs:
            keywords = [kw.lower() for kw in faq.get('keywords', [])]
            
            for keyword in keywords:
                if keyword in query_lower:
                    logger.info(f"✅ FAQ найден: {faq.get('question')}")
                    return {
                        'found': True,
                        'answer': faq.get('answer'),
                        'question': faq.get('question'),
                        'category': faq.get('category')
                    }
        
        logger.info("❌ FAQ не найден")
        return None

# АНАЛИЗ ЭМОЦИЙ
class EmotionAnalyzer:
    def __init__(self):
        self.negative_words = {
            'плохо', 'ужасно', 'отвратительно', 'кошмар', 'беда',
            'не работает', 'сломалось', 'проблема', 'ошибка', 'баг',
            'медленно', 'долго', 'не помогли', 'не отвечают', 'игнорируют',
            'разочарован', 'недоволен', 'возмущен', 'злой', 'бесит',
            'отстой', 'фигня', 'хуже', 'верните деньги', 'обман', 'мошенники'
        }
        
        self.positive_words = {
            'отлично', 'хорошо', 'супер', 'прекрасно', 'замечательно',
            'спасибо', 'благодарю', 'помогли', 'работает', 'быстро',
            'довольны', 'нравится', 'классно', 'круто', 'молодцы'
        }
        
        self.toxic_patterns = [
            r'\b(идиот|дурак|тупой|урод|мудак)\b',
            r'\b(сволочь|гад|мразь)\b'
        ]
    
    def analyze(self, text: str) -> Dict:
        text_lower = text.lower()
        
        positive_count = sum(1 for word in self.positive_words if word in text_lower)
        negative_count = sum(1 for word in self.negative_words if word in text_lower)
        
        if negative_count > positive_count:
            sentiment = "negative"
            confidence = min(0.5 + (negative_count * 0.15), 0.95)
        elif positive_count > negative_count:
            sentiment = "positive"
            confidence = min(0.5 + (positive_count * 0.15), 0.95)
        else:
            sentiment = "neutral"
            confidence = 0.6
        
        is_toxic = self._check_toxicity(text_lower)
        escalate = is_toxic or (sentiment == "negative" and negative_count >= 3)
        
        emotion_label = "😡 Токсичность" if is_toxic else {
            'positive': '😊 Позитив',
            'negative': '😟 Негатив',
            'neutral': '😐 Нейтрально'
        }.get(sentiment, '😐 Нейтрально')
        
        result = {
            'sentiment': sentiment,
            'confidence': round(confidence, 2),
            'is_toxic': is_toxic,
            'escalate': escalate,
            'emotion_label': emotion_label
        }
        
        logger.info(f"🎭 Эмоция: {emotion_label}")
        return result
    
    def _check_toxicity(self, text: str) -> bool:
        for pattern in self.toxic_patterns:
            if re.search(pattern, text, re.IGNORECASE):
                return True
        return False

# ИСТОРИЯ ПЕРЕПИСКИ
class HistoryService:
    def __init__(self):
        self.histories = {}
        self.load_history()
    
    def load_history(self):
        try:
            if Config.HISTORY_PATH.exists():
                with open(Config.HISTORY_PATH, 'r', encoding='utf-8') as f:
                    self.histories = json.load(f)
                logger.info(f"💾 История загружена: {len(self.histories)} пользователей")
            else:
                self.histories = {}
                self.save_history()
        except Exception as e:
            logger.error(f"❌ Ошибка загрузки истории: {e}")
            self.histories = {}
    
    def save_history(self):
        try:
            with open(Config.HISTORY_PATH, 'w', encoding='utf-8') as f:
                json.dump(self.histories, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"❌ Ошибка сохранения истории: {e}")
    
    def add_message(self, user_id: int, role: str, content: str, metadata: Optional[Dict] = None):
        user_id_str = str(user_id)
        
        if user_id_str not in self.histories:
            self.histories[user_id_str] = []
        
        message = {
            'role': role,
            'content': content,
            'timestamp': datetime.now().isoformat(),
            'metadata': metadata or {}
        }
        
        self.histories[user_id_str].append(message)
        max_length = Config.MAX_HISTORY_LENGTH * 2
        if len(self.histories[user_id_str]) > max_length:
            self.histories[user_id_str] = self.histories[user_id_str][-max_length:]
        
        self.save_history()
    
    def get_formatted_history(self, user_id: int, limit: Optional[int] = None) -> str:
        user_id_str = str(user_id)
        history = self.histories.get(user_id_str, [])
        
        if limit:
            history = history[-limit:]
        
        formatted = []
        for msg in history:
            role_name = "Пользователь" if msg['role'] == 'user' else "Бот"
            formatted.append(f"{role_name}: {msg['content']}")
        
        return "\n".join(formatted)

    def get_statistics(self):
        total_users = len(self.histories)
        total_messages = sum(len(messages) for messages in self.histories.values())
        return {
            'total_users': total_users,
            'total_messages': total_messages
        }

    def clear_history(self, user_id: int):
        user_id_str = str(user_id)
        if user_id_str in self.histories:
            del self.histories[user_id_str]
            self.save_history()

# LLM КЛИЕНТ
class LLMClient:
    def __init__(self):
        try:
            self.client = Client(provider=PollinationsAI)
            logger.info("🤖 LLM клиент инициализирован")
        except Exception as e:
            logger.error(f"❌ Ошибка инициализации LLM: {e}")
            self.client = None
    
    def generate_response(self, user_message: str, history: str = "", emotion_data: Optional[Dict] = None) -> Dict:
        if not self.client:
            return {
                'response': 'К сожалению, сервис временно недоступен.',
                'escalate': True
            }
        
        try:
            prompt = self._build_prompt(user_message, history, emotion_data)
            
            logger.info("📤 Отправка запроса к LLM...")
            response = self.client.chat.completions.create(
                model="openai-fast",
                messages=[{"role": "user", "content": prompt}],
                web_search=False
            )
            
            bot_reply = response.choices[0].message.content.strip()
            logger.info(f"📥 Ответ получен ({len(bot_reply)} символов)")
            
            result = self._parse_response(bot_reply)
            return result
            
        except Exception as e:
            logger.error(f"❌ Ошибка LLM: {e}")
            return {
                'response': 'Извините, произошла ошибка. Передаю оператору.',
                'escalate': True
            }
    
    def _build_prompt(self, user_message: str, history: str, emotion_data: Optional[Dict]) -> str:
        tone_instruction = ""
        if emotion_data:
            sentiment = emotion_data.get('sentiment', 'neutral')
            is_toxic = emotion_data.get('is_toxic', False)
            
            if is_toxic:
                tone_instruction = "\n⚠️ Пользователь токсичен. Будь вежлив и спокоен."
            elif sentiment == 'negative':
                tone_instruction = "\n💡 Пользователь недоволен. Будь сочувствующим."
            elif sentiment == 'positive':
                tone_instruction = "\n😊 Пользователь позитивен. Поддержи тон."
        
        history_section = f"\n\nИстория:\n{history}" if history else ""
        
        prompt = f"""Ты — бот поддержки. Правила:
1. Отвечай кратко и по делу
2. Будь вежливым
3. Если не знаешь — признайся
{tone_instruction}
{history_section}

Сообщение: "{user_message}"

Ответь в JSON:
{{
  "response": "<ответ>",
  "escalate": <true/false>
}}

escalate = true если: токсичность, сложный вопрос, технические проблемы"""
        
        return prompt.strip()
    
    def _parse_response(self, bot_reply: str) -> Dict:
        try:
            start = bot_reply.find('{')
            end = bot_reply.rfind('}') + 1
            
            if start != -1 and end > start:
                json_str = bot_reply[start:end]
                parsed = json.loads(json_str)
                
                if 'response' in parsed and 'escalate' in parsed:
                    return {
                        'response': parsed['response'],
                        'escalate': bool(parsed['escalate'])
                    }
            
            return {'response': bot_reply, 'escalate': False}
            
        except Exception as e:
            logger.error(f"❌ Ошибка парсинга: {e}")
            return {'response': bot_reply, 'escalate': False}

# ИНИЦИАЛИЗАЦИЯ СЕРВИСОВ
faq_service = FAQService()
emotion_analyzer = EmotionAnalyzer()
history_service = HistoryService()
llm_client = LLMClient()

# FASTAPI СЕРВЕР
app = FastAPI(title="Support Bot API")

@app.get("/")
async def root():
    return {
        "status": "running",
        "bot": "Support Bot",
        "version": "1.0.0"
    }

@app.post("/api/process", response_model=MessageResponse)
async def process_message(request: MessageRequest):
    try:
        user_id = request.user_id
        text = request.text
        
        logger.info(f"📨 Получено сообщение от user {user_id}: {text[:50]}...")
        emotion = emotion_analyzer.analyze(text)
        faq_result = faq_service.search(text)
        if faq_result:
            response_text = faq_result['answer']
            escalate = emotion.get('escalate', False)
            source = "faq"
            logger.info("✅ Ответ из FAQ")
        else:
            history = history_service.get_formatted_history(user_id, limit=5)
            llm_result = llm_client.generate_response(text, history, emotion)
            
            response_text = llm_result['response']
            escalate = llm_result.get('escalate', False) or emotion.get('escalate', False)
            source = "llm"
            logger.info("🤖 Ответ от LLM")
        
        history_service.add_message(user_id, 'user', text, emotion)
        history_service.add_message(user_id, 'bot', response_text)
        
        return MessageResponse(
            response=response_text,
            escalate=escalate,
            emotion=emotion,
            source=source
        )
        
    except Exception as e:
        logger.error(f"❌ Ошибка обработки: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/stats")
async def get_stats():
    stats = history_service.get_statistics()
    return {
        "total_users": stats['total_users'],
        "total_messages": stats['total_messages'],
        "faq_count": len(faq_service.faqs)
    }

# TELEGRAM БОТ
bot = Bot(token=Config.TELEGRAM_BOT_TOKEN)
dp = Dispatcher()

@dp.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "👋 Здравствуйте! Я бот службы поддержки.\n\n"
        "Задайте мне любой вопрос, и я постараюсь помочь!\n\n"
        "Команды:\n"
        "/start - начать работу\n"
        "/help - помощь\n"
        "/clear - очистить историю"
    )

@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(
        "ℹ️ Я могу помочь вам с:\n"
        "• Общими вопросами\n"
        "• Информацией о продуктах\n"
        "• Технической поддержкой\n\n"
        "Просто напишите ваш вопрос!"
    )

@dp.message(Command("clear"))
async def cmd_clear(message: Message):
    history_service.clear_history(message.from_user.id)
    await message.answer("🗑️ История переписки очищена!")

@dp.message()
async def handle_message(message: Message):
    try:
        request_data = MessageRequest(
            user_id=message.from_user.id,
            text=message.text
        )
        result = await process_message(request_data)
        response_text = result.response
        if result.escalate:
            response_text += "\n\n⚠️ Ваш запрос передан оператору."
        
        await message.answer(response_text)
        
    except Exception as e:
        logger.error(f"❌ Ошибка обработки сообщения: {e}")
        await message.answer(
            "Извините, произошла ошибка. Попробуйте позже или обратитесь к оператору."
        )

# ЗАПУСК
async def main():
    logger.info("🚀 Запуск Support Bot...")
    logger.info(f"📱 Telegram Bot Token: {Config.TELEGRAM_BOT_TOKEN[:10]}...")

    # Запуск FastAPI и Aiogram
    config = uvicorn.Config(app, host=Config.API_HOST, port=Config.API_PORT)
    server = uvicorn.Server(config)
    await asyncio.gather(dp.start_polling(bot), server.serve())

if __name__ == "__main__":
    asyncio.run(main())