import json
import os
import smtplib
import sqlite3
from email.mime.text import MIMEText
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from openai import OpenAI
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters, ContextTypes


load_dotenv()


def init_db():
    conn = sqlite3.connect("tasks.db")
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipients_json TEXT NOT NULL,
            task_text TEXT NOT NULL,
            deadline TEXT NOT NULL,
            deadline_date TEXT NOT NULL,
            status TEXT NOT NULL,
            reminder_day_before_sent INTEGER NOT NULL DEFAULT 0,
            reminder_same_day_sent INTEGER NOT NULL DEFAULT 0,
            reminder_overdue_sent INTEGER NOT NULL DEFAULT 0
        )
    """)

    conn.commit()
    conn.close()


def save_task_to_db(task):
    conn = sqlite3.connect("tasks.db")
    cursor = conn.cursor()

    recipients_json = json.dumps(task["recipients_data"], ensure_ascii=False)

    cursor.execute("""
        INSERT INTO tasks (
            recipients_json,
            task_text,
            deadline,
            deadline_date,
            status,
            reminder_day_before_sent,
            reminder_same_day_sent,
            reminder_overdue_sent
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        recipients_json,
        task["task_text"],
        task["deadline"],
        task["deadline_date"],
        task["status"],
        int(task["reminder_day_before_sent"]),
        int(task["reminder_same_day_sent"]),
        int(task["reminder_overdue_sent"])
    ))

    conn.commit()
    conn.close()


def load_tasks_from_db():
    conn = sqlite3.connect("tasks.db")
    cursor = conn.cursor()

    cursor.execute("""
        SELECT
            id,
            recipients_json,
            task_text,
            deadline,
            deadline_date,
            status,
            reminder_day_before_sent,
            reminder_same_day_sent,
            reminder_overdue_sent
        FROM tasks
        ORDER BY id DESC
    """)

    rows = cursor.fetchall()
    conn.close()

    tasks = []
    for row in rows:
        tasks.append({
            "id": row[0],
            "recipients_json": row[1],
            "task_text": row[2],
            "deadline": row[3],
            "deadline_date": row[4],
            "status": row[5],
            "reminder_day_before_sent": bool(row[6]),
            "reminder_same_day_sent": bool(row[7]),
            "reminder_overdue_sent": bool(row[8])
        })

    return tasks


def load_active_tasks_from_db():
    conn = sqlite3.connect("tasks.db")
    cursor = conn.cursor()

    cursor.execute("""
        SELECT
            id,
            recipients_json,
            task_text,
            deadline,
            deadline_date,
            status,
            reminder_day_before_sent,
            reminder_same_day_sent,
            reminder_overdue_sent
        FROM tasks
        WHERE status = 'active'
        ORDER BY id DESC
    """)

    rows = cursor.fetchall()
    conn.close()

    tasks = []
    for row in rows:
        tasks.append({
            "id": row[0],
            "recipients_json": row[1],
            "task_text": row[2],
            "deadline": row[3],
            "deadline_date": row[4],
            "status": row[5],
            "reminder_day_before_sent": bool(row[6]),
            "reminder_same_day_sent": bool(row[7]),
            "reminder_overdue_sent": bool(row[8])
        })

    return tasks


def load_tasks_for_reminders_from_db():
    return load_active_tasks_from_db()


def cancel_task_in_db(task_id):
    conn = sqlite3.connect("tasks.db")
    cursor = conn.cursor()

    cursor.execute("""
        UPDATE tasks
        SET status = 'cancelled'
        WHERE id = ?
    """, (task_id,))

    conn.commit()
    conn.close()


def update_reminder_flags_in_db(task_id, day_before_sent, same_day_sent, overdue_sent):
    conn = sqlite3.connect("tasks.db")
    cursor = conn.cursor()

    cursor.execute("""
        UPDATE tasks
        SET reminder_day_before_sent = ?,
            reminder_same_day_sent = ?,
            reminder_overdue_sent = ?
        WHERE id = ?
    """, (
        int(day_before_sent),
        int(same_day_sent),
        int(overdue_sent),
        task_id
    ))

    conn.commit()
    conn.close()


TOKEN = os.getenv("TOKEN")
PASSWORD = os.getenv("PASSWORD")

SMTP_SERVER = os.getenv("SMTP_SERVER")
SMTP_PORT_RAW = os.getenv("SMTP_PORT")
SMTP_EMAIL = os.getenv("SMTP_EMAIL")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL")


if not TOKEN:
    raise ValueError("В .env не найден TOKEN")

if not PASSWORD:
    raise ValueError("В .env не найден PASSWORD")

if not SMTP_SERVER:
    raise ValueError("В .env не найден SMTP_SERVER")

if not SMTP_PORT_RAW:
    raise ValueError("В .env не найден SMTP_PORT")

if not SMTP_EMAIL:
    raise ValueError("В .env не найден SMTP_EMAIL")

if not SMTP_PASSWORD:
    raise ValueError("В .env не найден SMTP_PASSWORD")

if not OPENROUTER_API_KEY:
    raise ValueError("В .env не найден OPENROUTER_API_KEY")

if not OPENROUTER_BASE_URL:
    raise ValueError("В .env не найден OPENROUTER_BASE_URL")

if not OPENROUTER_MODEL:
    raise ValueError("В .env не найден OPENROUTER_MODEL")


SMTP_PORT = int(SMTP_PORT_RAW)

client = OpenAI(
    base_url=OPENROUTER_BASE_URL,
    api_key=OPENROUTER_API_KEY
)


authorized_users = set()

employees = {
    "иванов": {
        "full_name": "Иванов Иван Иванович",
        "email": SMTP_EMAIL
    },
    "петров": {
        "full_name": "Петров Пётр Петрович",
        "email": SMTP_EMAIL
    },
    "сидорова": {
        "full_name": "Сидорова Анна Сергеевна",
        "email": SMTP_EMAIL
    }
}

user_tasks = {}
waiting_for_cancel_choice = set()
waiting_for_task_input = set()
cancel_task_options = {}


def get_main_menu_markup():
    keyboard = [
        ["➕ Новая задача", "📋 Активные задачи"],
        ["❌ Отменить задачу", "🔔 Проверить напоминания"],
        ["🗄️ База данных", "ℹ️ Справка"]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)


def get_confirm_task_markup():
    keyboard = [
        ["✅ ОТПРАВИТЬ", "❌ ОТМЕНА"],
        ["⬅️ Назад"]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)


def get_cancel_tasks_markup(tasks):
    keyboard = []

    for i, _task in enumerate(tasks, start=1):
        keyboard.append([str(i)])

    keyboard.append(["⬅️ Назад"])
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)


def parse_task_with_ai(text):
    prompt = f"""
Ты помощник, который разбирает задачи руководителя для сотрудников.

Нужно извлечь из текста:
1. recipients — список сотрудников из набора: иванов, петров, сидорова
2. task_text — краткое описание задачи
3. deadline — срок из текста

Ответ верни СТРОГО в JSON и больше ничего не пиши.

Формат ответа:
{{
  "recipients": ["иванов"],
  "task_text": "...",
  "deadline": "..."
}}

Если сотрудников несколько, верни их всех в списке:
{{
  "recipients": ["иванов", "петров"],
  "task_text": "...",
  "deadline": "..."
}}

Если не удалось определить хотя бы одно поле, верни:
{{
  "recipients": [],
  "task_text": "",
  "deadline": ""
}}

Текст задачи:
{text}
"""

    try:
        response = client.chat.completions.create(
            model=OPENROUTER_MODEL,
            messages=[
                {"role": "user", "content": prompt}
            ]
        )

        content = response.choices[0].message.content.strip()

        if content.startswith("```"):
            content = content.replace("```json", "").replace("```", "").strip()

        data = json.loads(content)

        recipients = data.get("recipients", [])
        task_text = str(data.get("task_text", "")).strip()
        deadline = str(data.get("deadline", "")).strip().lower()

        if not isinstance(recipients, list):
            return None

        recipients = [str(name).strip().lower() for name in recipients if str(name).strip()]

        if not recipients or not task_text or not deadline:
            return None

        return {
            "recipients": recipients,
            "task_text": task_text,
            "deadline": deadline
        }

    except Exception as e:
        print("Ошибка LLM:", e)
        return None


def find_employee(recipient_text):
    key = recipient_text.strip().lower()
    return employees.get(key)


def calculate_deadline_date(deadline_text):
    today = datetime.now().date()
    deadline_text = deadline_text.strip().lower()

    if deadline_text == "сегодня":
        return str(today)

    if deadline_text == "завтра":
        return str(today + timedelta(days=1))

    weekdays = {
        "понедельника": 0,
        "вторника": 1,
        "среды": 2,
        "четверга": 3,
        "пятницы": 4,
        "субботы": 5,
        "воскресенья": 6
    }

    if deadline_text.startswith("до "):
        day_name = deadline_text.replace("до ", "").strip()

        if day_name in weekdays:
            target_weekday = weekdays[day_name]
            current_weekday = today.weekday()

            days_ahead = target_weekday - current_weekday
            if days_ahead <= 0:
                days_ahead += 7

            return str(today + timedelta(days=days_ahead))

    return str(today)


def send_email(to_email, full_name, task_text, deadline):
    subject = "Новая задача"

    body = (
        f"Здравствуйте, {full_name}!\n\n"
        f"Вам поставлена задача:\n{task_text}\n\n"
        f"Срок: {deadline}\n\n"
        f"Это письмо отправлено автоматически."
    )

    msg = MIMEText(body, _charset="utf-8")
    msg["Subject"] = subject
    msg["From"] = SMTP_EMAIL
    msg["To"] = to_email

    server = smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, timeout=30)
    server.login(SMTP_EMAIL, SMTP_PASSWORD)
    server.sendmail(SMTP_EMAIL, to_email, msg.as_string())
    server.quit()


def send_cancel_email(to_email, full_name, task_text, deadline):
    subject = "Отмена задачи"

    body = (
        f"Здравствуйте, {full_name}!\n\n"
        f"Ранее поставленная задача отменена.\n\n"
        f"Задача:\n{task_text}\n\n"
        f"Срок был: {deadline}\n\n"
        f"Это письмо отправлено автоматически."
    )

    msg = MIMEText(body, _charset="utf-8")
    msg["Subject"] = subject
    msg["From"] = SMTP_EMAIL
    msg["To"] = to_email

    server = smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, timeout=30)
    server.login(SMTP_EMAIL, SMTP_PASSWORD)
    server.sendmail(SMTP_EMAIL, to_email, msg.as_string())
    server.quit()


def send_reminder_email(to_email, full_name, task_text, deadline, reminder_type):
    subject = "Напоминание о задаче"

    if reminder_type == "day_before":
        intro = "Напоминание: срок задачи наступит завтра."
    elif reminder_type == "same_day":
        intro = "Напоминание: срок задачи наступает сегодня."
    elif reminder_type == "overdue":
        intro = "Напоминание: срок задачи уже прошёл."
    else:
        intro = "Напоминание о задаче."

    body = (
        f"Здравствуйте, {full_name}!\n\n"
        f"{intro}\n\n"
        f"Задача:\n{task_text}\n\n"
        f"Срок: {deadline}\n\n"
        f"Это письмо отправлено автоматически."
    )

    msg = MIMEText(body, _charset="utf-8")
    msg["Subject"] = subject
    msg["From"] = SMTP_EMAIL
    msg["To"] = to_email

    server = smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, timeout=30)
    server.login(SMTP_EMAIL, SMTP_PASSWORD)
    server.sendmail(SMTP_EMAIL, to_email, msg.as_string())
    server.quit()


def check_and_send_reminders():
    tasks = load_tasks_for_reminders_from_db()
    today = datetime.now().date()
    sent_count = 0

    for task in tasks:
        deadline_date_str = task.get("deadline_date")
        if not deadline_date_str:
            continue

        try:
            deadline_date = datetime.strptime(deadline_date_str, "%Y-%m-%d").date()
        except ValueError:
            continue

        recipients = json.loads(task["recipients_json"])
        day_before_date = deadline_date - timedelta(days=1)

        day_before_sent = task["reminder_day_before_sent"]
        same_day_sent = task["reminder_same_day_sent"]
        overdue_sent = task["reminder_overdue_sent"]

        try:
            if today == day_before_date and not day_before_sent:
                for recipient in recipients:
                    send_reminder_email(
                        to_email=recipient["email"],
                        full_name=recipient["full_name"],
                        task_text=task["task_text"],
                        deadline=task["deadline"],
                        reminder_type="day_before"
                    )
                    sent_count += 1

                day_before_sent = True

            if today == deadline_date and not same_day_sent:
                for recipient in recipients:
                    send_reminder_email(
                        to_email=recipient["email"],
                        full_name=recipient["full_name"],
                        task_text=task["task_text"],
                        deadline=task["deadline"],
                        reminder_type="same_day"
                    )
                    sent_count += 1

                same_day_sent = True

            if today > deadline_date and not overdue_sent:
                for recipient in recipients:
                    send_reminder_email(
                        to_email=recipient["email"],
                        full_name=recipient["full_name"],
                        task_text=task["task_text"],
                        deadline=task["deadline"],
                        reminder_type="overdue"
                    )
                    sent_count += 1

                overdue_sent = True

            update_reminder_flags_in_db(
                task["id"],
                day_before_sent,
                same_day_sent,
                overdue_sent
            )

        except Exception as e:
            print(f"Ошибка при отправке напоминания: {e}")

    print(f"Проверка напоминаний завершена. Отправлено писем: {sent_count}")
    return sent_count


async def show_main_menu(update: Update, text="🏠 Главное меню"):
    await update.message.reply_text(text, reply_markup=get_main_menu_markup())


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🔐 Введите пароль:")


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = (
        "📘 Справка по боту\n\n"
        "Используйте кнопки меню, писать команды вручную не нужно.\n\n"
        "Что можно делать:\n"
        "➕ Новая задача — создать задачу\n"
        "📋 Активные задачи — посмотреть текущие задачи\n"
        "❌ Отменить задачу — отменить задачу по номеру\n"
        "🔔 Проверить напоминания — вручную запустить проверку\n"
        "🗄️ База данных — посмотреть задачи из SQLite\n"
        "ℹ️ Справка — показать это сообщение\n\n"
        "Как пользоваться:\n"
        "1. Нажмите ➕ Новая задача\n"
        "2. Введите задачу обычным текстом\n"
        "   Например:\n"
        "   Иванову и Петрову подготовить отчёт до понедельника\n"
        "3. Проверьте, как бот понял задачу\n"
        "4. Нажмите ✅ ОТПРАВИТЬ или ❌ ОТМЕНА"
    )

    await update.message.reply_text(help_text, reply_markup=get_main_menu_markup())


async def show_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tasks = load_active_tasks_from_db()

    if not tasks:
        await update.message.reply_text("📭 Активных задач нет", reply_markup=get_main_menu_markup())
        return

    message = "📋 Активные задачи:\n\n"

    for i, task in enumerate(tasks, start=1):
        recipients = json.loads(task["recipients_json"])
        recipients_text = ", ".join([r["full_name"] for r in recipients])

        message += (
            f"{i}. 👥 {recipients_text}\n"
            f"   📝 {task['task_text']}\n"
            f"   ⏳ {task['deadline']}\n"
            f"   📅 {task['deadline_date']}\n\n"
        )

    await update.message.reply_text(message, reply_markup=get_main_menu_markup())


async def cancel_task_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tasks = load_active_tasks_from_db()

    if not tasks:
        await update.message.reply_text("📭 Активных задач нет", reply_markup=get_main_menu_markup())
        return

    cancel_task_options[update.message.from_user.id] = tasks
    waiting_for_cancel_choice.add(update.message.from_user.id)

    message = "❌ Выберите номер задачи для отмены:\n\n"

    for i, task in enumerate(tasks, start=1):
        recipients = json.loads(task["recipients_json"])
        recipients_text = ", ".join([r["full_name"] for r in recipients])

        message += (
            f"{i}. 👥 {recipients_text}\n"
            f"   📝 {task['task_text']}\n"
            f"   ⏳ {task['deadline']}\n\n"
        )

    await update.message.reply_text(
        message,
        reply_markup=get_cancel_tasks_markup(tasks)
    )


async def check_reminders_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sent_count = check_and_send_reminders()
    await update.message.reply_text(
        f"🔔 Проверка напоминаний завершена. Отправлено писем: {sent_count}",
        reply_markup=get_main_menu_markup()
    )


async def db_tasks_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tasks = load_tasks_from_db()

    if not tasks:
        await update.message.reply_text("🗄️ В базе данных задач пока нет", reply_markup=get_main_menu_markup())
        return

    message = "🗄️ Задачи из SQLite:\n\n"

    for task in tasks[:10]:
        recipients = json.loads(task["recipients_json"])
        recipients_text = ", ".join([r["full_name"] for r in recipients])

        message += (
            f"ID: {task['id']}\n"
            f"👥 {recipients_text}\n"
            f"📝 {task['task_text']}\n"
            f"⏳ {task['deadline']}\n"
            f"📅 {task['deadline_date']}\n"
            f"📌 {task['status']}\n"
            f"🔔 За день: {'да' if task['reminder_day_before_sent'] else 'нет'}\n"
            f"🔔 В день: {'да' if task['reminder_same_day_sent'] else 'нет'}\n"
            f"🔔 Просрочено: {'да' if task['reminder_overdue_sent'] else 'нет'}\n\n"
        )

    await update.message.reply_text(message, reply_markup=get_main_menu_markup())


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id
    text = update.message.text.strip()

    # Авторизация
    if user_id not in authorized_users:
        if text == PASSWORD:
            authorized_users.add(user_id)
            await update.message.reply_text(
                "✅ Добро пожаловать!\n\n"
                "Теперь используйте кнопки ниже 👇",
                reply_markup=get_main_menu_markup()
            )
        else:
            await update.message.reply_text("❌ Неверный пароль, попробуйте снова")
        return

    # Назад
    if text == "⬅️ Назад":
        waiting_for_task_input.discard(user_id)
        waiting_for_cancel_choice.discard(user_id)
        user_tasks.pop(user_id, None)
        cancel_task_options.pop(user_id, None)
        await show_main_menu(update)
        return

    # Главное меню
    if text == "➕ Новая задача":
        waiting_for_task_input.add(user_id)
        await update.message.reply_text(
            "📝 Введите задачу обычным текстом.\n\n"
            "Примеры:\n"
            "Иванов, подготовить отчёт по продажам до понедельника\n"
            "Иванову и Петрову сверить акты до пятницы",
            reply_markup=ReplyKeyboardMarkup([["⬅️ Назад"]], resize_keyboard=True)
        )
        return

    if text == "📋 Активные задачи":
        await show_tasks(update, context)
        return

    if text == "❌ Отменить задачу":
        await cancel_task_command(update, context)
        return

    if text == "🔔 Проверить напоминания":
        await check_reminders_command(update, context)
        return

    if text == "🗄️ База данных":
        await db_tasks_command(update, context)
        return

    if text == "ℹ️ Справка":
        await help_command(update, context)
        return

    # Выбор задачи для отмены
    if user_id in waiting_for_cancel_choice:
        tasks = cancel_task_options.get(user_id, [])

        if not text.isdigit():
            await update.message.reply_text("🔢 Пожалуйста, нажмите кнопку с номером задачи.")
            return

        task_number = int(text)

        if task_number < 1 or task_number > len(tasks):
            await update.message.reply_text("⚠️ Неверный номер задачи.")
            return

        selected_task = tasks[task_number - 1]
        cancel_task_in_db(selected_task["id"])
        waiting_for_cancel_choice.remove(user_id)
        cancel_task_options.pop(user_id, None)

        try:
            recipients = json.loads(selected_task["recipients_json"])

            for recipient in recipients:
                send_cancel_email(
                    to_email=recipient["email"],
                    full_name=recipient["full_name"],
                    task_text=selected_task["task_text"],
                    deadline=selected_task["deadline"]
                )

            await update.message.reply_text(
                "❌ Задача отменена, письма отправлены",
                reply_markup=get_main_menu_markup()
            )
        except Exception as e:
            await update.message.reply_text(
                f"⚠️ Задача отменена, но письма об отмене отправить не удалось:\n{e}",
                reply_markup=get_main_menu_markup()
            )

        return

    # Подтверждение черновика
    if user_id in user_tasks:
        if text.lower() in ["отправить", "✅ отправить"]:
            task = user_tasks[user_id]

            try:
                for recipient in task["recipients_data"]:
                    send_email(
                        to_email=recipient["email"],
                        full_name=recipient["full_name"],
                        task_text=task["task_text"],
                        deadline=task["deadline"]
                    )

                save_task_to_db(task)

                recipients_text = ", ".join([r["full_name"] for r in task["recipients_data"]])

                await update.message.reply_text(
                    "✅ Письма успешно отправлены!\n\n"
                    f"👥 Адресаты: {recipients_text}\n"
                    f"📝 Задача: {task['task_text']}\n"
                    f"⏳ Срок: {task['deadline']}",
                    reply_markup=get_main_menu_markup()
                )

            except Exception as e:
                await update.message.reply_text(
                    f"⚠️ Ошибка при отправке писем:\n{e}",
                    reply_markup=get_main_menu_markup()
                )

            del user_tasks[user_id]
            waiting_for_task_input.discard(user_id)
            return

        elif text.lower() in ["отмена", "❌ отмена"]:
            del user_tasks[user_id]
            waiting_for_task_input.discard(user_id)
            await update.message.reply_text(
                "❌ Задача отменена",
                reply_markup=get_main_menu_markup()
            )
            return

        else:
            await update.message.reply_text(
                "📌 Сейчас у вас уже есть черновик задачи.\n"
                "Выберите действие кнопкой ниже:",
                reply_markup=get_confirm_task_markup()
            )
            return

    # Ввод новой задачи
    if user_id in waiting_for_task_input:
        parsed_task = parse_task_with_ai(text)

        if parsed_task is None:
            await update.message.reply_text(
                "🤖 Я не смог понять задачу.\n\n"
                "Попробуйте написать понятнее, например:\n"
                "Иванову и Петрову подготовить отчёт по продажам до понедельника",
                reply_markup=ReplyKeyboardMarkup([["⬅️ Назад"]], resize_keyboard=True)
            )
            return

        recipients_data = []
        unknown_recipients = []

        for recipient_name in parsed_task["recipients"]:
            employee = find_employee(recipient_name)
            if employee is None:
                unknown_recipients.append(recipient_name)
            else:
                recipients_data.append({
                    "recipient": recipient_name,
                    "full_name": employee["full_name"],
                    "email": employee["email"]
                })

        if unknown_recipients:
            unknown_text = ", ".join(unknown_recipients)
            await update.message.reply_text(
                f"⚠️ Эти сотрудники не найдены в справочнике: {unknown_text}\n\n"
                "Попробуйте одного из этих сотрудников:\n"
                "👤 Иванов\n"
                "👤 Петров\n"
                "👤 Сидорова",
                reply_markup=ReplyKeyboardMarkup([["⬅️ Назад"]], resize_keyboard=True)
            )
            return

        if not recipients_data:
            await update.message.reply_text(
                "⚠️ Не удалось определить адресатов.",
                reply_markup=ReplyKeyboardMarkup([["⬅️ Назад"]], resize_keyboard=True)
            )
            return

        task_data = {
            "recipients": parsed_task["recipients"],
            "recipients_data": recipients_data,
            "task_text": parsed_task["task_text"],
            "deadline": parsed_task["deadline"],
            "deadline_date": calculate_deadline_date(parsed_task["deadline"]),
            "status": "active",
            "reminder_day_before_sent": False,
            "reminder_same_day_sent": False,
            "reminder_overdue_sent": False
        }

        user_tasks[user_id] = task_data

        recipients_text = "\n".join(
            [f"• {recipient['full_name']} ({recipient['email']})" for recipient in recipients_data]
        )

        await update.message.reply_text(
            "📋 Я понял задачу так:\n\n"
            f"👥 Адресаты:\n{recipients_text}\n\n"
            f"📝 Задача: {task_data['task_text']}\n"
            f"⏳ Срок: {task_data['deadline']}\n"
            f"📅 Дата дедлайна: {task_data['deadline_date']}",
            reply_markup=get_confirm_task_markup()
        )
        return

    # Если пользователь просто что-то написал не по сценарию
    await update.message.reply_text(
        "👇 Используйте кнопки главного меню",
        reply_markup=get_main_menu_markup()
    )


def main():
    init_db()

    scheduler = BackgroundScheduler()
    scheduler.add_job(check_and_send_reminders, "interval", minutes=1)
    scheduler.start()

    app = ApplicationBuilder().token(TOKEN).build()

    # Команды оставлены как запасной вариант
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("tasks", show_tasks))
    app.add_handler(CommandHandler("cancel_task", cancel_task_command))
    app.add_handler(CommandHandler("check_reminders", check_reminders_command))
    app.add_handler(CommandHandler("db_tasks", db_tasks_command))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    print("Бот запущен...")
    app.run_polling()


if __name__ == "__main__":
    main()