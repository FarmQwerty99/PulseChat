# PulseChat Enterprise

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLAlchemy 2.0](https://img.shields.io/badge/SQLAlchemy-2.0-D71F00?logo=sqlalchemy&logoColor=white)](https://www.sqlalchemy.org/)
[![WebSockets](https://img.shields.io/badge/WebSockets-realtime-5B5B5B)](https://developer.mozilla.org/docs/Web/API/WebSockets_API)
[![Gemini AI](https://img.shields.io/badge/Google-Gemini-8E75B2?logo=googlegemini&logoColor=white)](https://ai.google.dev/)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

PulseChat Enterprise — асинхронный веб-мессенджер на FastAPI с модульной
архитектурой, обменом сообщениями в реальном времени и подключаемыми функциями.
Ядро работает локально без облачных сервисов, а для production поддерживает
PostgreSQL, Redis и Supabase Storage.

## Ключевые возможности

- **Модульный монолит (Modular Monolith):** общие сервисы ядра и независимые
  плагины с собственными API и браузерными ресурсами.
- **Отказоустойчивость:** сбой отдельного плагина или внешнего сервиса не должен
  останавливать остальную часть приложения.
- **Гибридное хранение:** SQLite и локальный каталог для разработки; PostgreSQL,
  Redis и Supabase Storage для облачного развертывания.
- **Без сборщика фронтенда:** HTML5, CSS и ES-модули загружаются напрямую.

## Архитектура ядра v2.0

- **`PluginRegistry`** обнаруживает плагины при запуске, отслеживает их состояние
  и использует Circuit Breaker для деградации модулей после повторяющихся ошибок.
- **`EventBus`** асинхронно доставляет события подписчикам, не прерывая остальных
  обработчиков при сбое одного из них.
- **`HookPipeline`** запускает расширяемые проверки бизнес-действий, например,
  проверки перед отправкой сообщения.
- **`SafeCache`** предпочитает Redis и автоматически переключается на
  потокобезопасный in-memory кэш с TTL.
- **`StorageService`** сохраняет медиа в Supabase Storage или, в локальном режиме,
  в `local_media/`.
- **Динамические UI-слоты** позволяют плагинам добавлять интерфейс в общий shell
  через согласованные точки расширения.
- **SQLAlchemy 2.0 и Alembic** обеспечивают асинхронный доступ к БД и версионирование
  схемы.

Подробнее о контрактах ядра, БД и создании плагинов — в
[ARCHITECTURE.md](ARCHITECTURE.md).

## Плагины

| Плагин | Возможности |
| --- | --- |
| **`auth`** | Регистрация с подтверждением email, JWT-сессии, восстановление пароля и профиль. |
| **`social`** | Поиск пользователей по `@username` и `#public_id`, заявки в друзья в реальном времени и чёрный список. |
| **`chat`** | Личные чаты по WebSocket, Optimistic UI, ответы, редактирование, удаление «у себя» и «у всех», онлайн-статусы и индикатор набора текста. |
| **`ai_bot`** | Изолированный персональный чат 1-на-1 с Google Gemini и потоковой выдачей ответа. |
| **`media`** | Загрузка фото и видео, Drag & Drop, запись голосовых сообщений через MediaRecorder, стикеры и Lightbox с зумом. |
| **`admin`** | RBAC, жалобы со снимками сообщений, модерация пользователей, временные и постоянные баны, журнал аудита. |

Плагины подключаются автоматически из `plugins/`. API ядра доступно в `/api`,
а состояние приложения и модулей — в `/api/system/status`.

## Быстрый старт

### 1. Локально — SQLite и локальное хранилище

Требуется Python 3.12+.

```shell
python -m venv .venv
```

Активируйте виртуальное окружение:

```powershell
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
```

```shell
# Linux / macOS
source .venv/bin/activate
```

Затем установите зависимости и запустите сервер:

```shell
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload
```

При отсутствии `DATABASE_URL`, `REDIS_URL` и ключей Supabase приложение
использует SQLite (`local_pulse.db`), in-memory кэш и локальные файлы. Скопируйте
`.env.example` в `.env`, если хотите указать почту первого администратора,
настроить SMTP или подключить Gemini.

Откройте <http://127.0.0.1:8000>. Проверки состояния: `/api/system/status` и
`/health`.

### 2. Docker Compose — приложение, PostgreSQL и Redis

Установите Docker с поддержкой `docker compose`, затем:

```powershell
Copy-Item .env.example .env
docker compose up --build
```

В Bash замените первую команду на `cp .env.example .env`. Compose запускает
PostgreSQL 16, Redis 7 и приложение; локальная база PostgreSQL хранится в volume
`postgres_data`, медиа — в `local_media/`. Приложение доступно на
<http://localhost:8000>. Учетные данные PostgreSQL в Compose предназначены только
для разработки — замените их перед любым публичным развертыванием.

Остановить сервисы, сохранив данные:

```shell
docker compose down
```

### 3. Облачный деплой или VPS

Для Render/Railway выберите сборку из `Dockerfile`, задайте переменные окружения
из таблицы ниже и используйте pre-deploy/release шаг для применения миграций:

```shell
alembic upgrade head
```

На VPS эта же команда должна выполняться до запуска новой версии приложения.
Не запускайте миграции конкурентно из нескольких реплик.

| Переменная | Назначение |
| --- | --- |
| `ENV` | Установите `production`. |
| `SECRET_KEY` | Случайный секрет для JWT. Сгенерируйте, например, командой `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `DATABASE_URL` | PostgreSQL URL от Supabase или другого провайдера. Поддерживаются `postgres://` и `postgresql://`; приложение преобразует их в `postgresql+asyncpg://`. Параметр `sslmode=require` также преобразуется для asyncpg. |
| `REDIS_URL` | URL Redis от Upstash; для TLS используйте предоставленный провайдером `rediss://` URL. |
| `SUPABASE_URL`, `SUPABASE_KEY` | Необязательны для API, нужны для Supabase Storage. Создайте bucket `pulse-media`. |
| `GEMINI_API_KEY` | Необязателен; включает ответы Gemini для персональных AI-чатов. |
| `ADMIN_EMAIL` | Необязателен; задаёт email первого администратора. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | Настройки почты для подтверждения регистрации и восстановления пароля. |

Платформа обычно передаёт порт приложения в `PORT`; Dockerfile использует его и
по умолчанию слушает порт `8000`. Для health check используйте
`/api/system/status` или `/health`. При `ENV=production` локальное файловое
хранилище отключено: настройте Supabase Storage для медиа.

## Настройки и безопасность

- Не публикуйте `.env`, ключи API, JWT-секреты, файлы БД и пользовательские медиа.
  Эти файлы исключены из Docker-контекста через `.dockerignore`.
- `.env.example` содержит только шаблон переменных; секреты в нём не задаются.
- Назначьте первого администратора через `ADMIN_EMAIL` или предусмотренный
  механизм автоматического назначения при пустом списке администраторов.
- Для production используйте TLS, секреты провайдера, надёжные пароли БД и
  постоянные managed-сервисы PostgreSQL/Redis/Storage.
- `/api/system/status` показывает состояния модулей, а `/health` дополнительно
  проверяет доступность БД и хранилища.

### Известные проблемы безопасности

Последняя проверка проекта выявила две проблемы высокого приоритета:

- Потенциальный stored XSS: некоторые пользовательские имена и названия/
  описания групп попадают в `innerHTML` без безопасного экранирования.
- Если SMTP не настроен, API возвращает код подтверждения/сброса пароля в
  `dev_code`. Сейчас этот fallback не ограничен `ENV=local`; одного
  `ENV=production` недостаточно, чтобы отключить его.

Не разворачивайте приложение публично без SMTP и исправления этих проблем.
Подробности, затронутые места и рекомендации: [SECURITY-REVIEW.md](SECURITY-REVIEW.md).
