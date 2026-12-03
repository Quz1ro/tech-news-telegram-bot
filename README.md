# IT Новини

Telegram-бот збирає новини про ШІ, розробку, ґаджети, стартапи й кібербезпеку та надсилає їх в один чат або канал. Потрібен Python 3.11 чи новіший. Зовнішніх бібліотек немає.

| Джерело | Тема |
| --- | --- |
| [ШІ ДВІЖ](https://t.me/s/ai_dvizh) | Релізи моделей та ШІ-інструментів |
| [DOU #tech](https://t.me/s/dou_tech) | Розробка |
| [Межа](https://t.me/s/mezhamedia) | Ґаджети й софт |
| [AIN](https://t.me/ain_ukraine) | Стартапи й бізнес |
| [Держспецзв’язку](https://t.me/s/dsszzi_official) | Кіберзагрози |
| [Neurobatya](https://t.me/s/nneurobatyaa) | ШІ-інструменти й моделі |

Бот читає публічні вебсторінки Telegram. Якщо серед них менше трьох нових матеріалів, він також перевіряє RSS DOU та OpenAI. Бот розбирає дайджести «ШІ ДВІЖ» на окремі новини й відсіює повтори за посиланнями та схожістю заголовків. Переклади, сильно перефразовані заголовки та окремі промо можуть пройти фільтри. Якщо Telegram змінить вебсторінки, зчитування доведеться оновити.

## Перегляд за темою

У чаті з ботом відкрийте пошук і введіть `#ШІ_новини` для матеріалів про штучний інтелект або `#Загальні_новини` для решти IT-новин. Бот додає одну мітку до кожного нового повідомлення за темою джерела й заголовком. Якщо заголовок не містить впізнаваних ознак ШІ, матеріал може потрапити до загальної добірки. Мітки з’являються в нових повідомленнях.

## Запуск на GitHub

1. Для публічного каналу додайте бота адміністратором із правом публікації. Як `TELEGRAM_CHAT_ID` можна використати `@назва_каналу` з латинським юзернеймом. Для особистого чату спочатку відкрийте свого бота й натисніть **Start**, тоді використайте числовий ID чату. Для приватного каналу також потрібен числовий ID.
2. У репозиторії відкрийте **Settings → Secrets and variables → Actions → New repository secret**. Створіть `TELEGRAM_BOT_TOKEN` із токеном від BotFather і `TELEGRAM_CHAT_ID` з адресою чату або каналу. Тримайте токен у GitHub Secrets.
3. Відкрийте **Actions → IT Новини → Run workflow**. Для перевірки залиште прапорець увімкненим. Для першої реальної відправки зніміть його.

Без секретів workflow виконує перевірку джерел і показує відібрані заголовки в журналі. Після налаштування секретів GitHub Actions запускає бота щогодини на 17-й хвилині. GitHub може затримати запланований запуск. Перший запуск бере матеріали за останні 24 години. Наступні перевіряють останні 72 години та пропускають уже надіслані матеріали. За запуск бот надсилає до 12 повідомлень.

Workflow зберігає історію в гілці `bot-state`. У публічному репозиторії ця гілка також публічна. Програма записує історію після кожної підтвердженої відправки, а workflow зберігає її навіть після помилки надсилання. Якщо GitHub не збереже історію або Telegram прийме повідомлення, але відповідь загубиться, наступний запуск може його повторити.

## Локальна перевірка

```sh
python3 bot.py --dry-run
```

Без `--dry-run` програма читає `TELEGRAM_BOT_TOKEN` і `TELEGRAM_CHAT_ID` зі змінних середовища та зберігає історію в локальному `state.json`.

## Цілодобовий запуск на Linux VPS

Режим `--watch` перевіряє канали Telegram щохвилини й перевіряє резервні RSS до одного разу на 15 хвилин. Якщо відправлення тимчасово не вдається, матеріали залишаються доступними для наступної спроби. Коли Telegram обмежує частоту надсилання, бот витримує паузу, яку повернув Telegram. Сервіс systemd запускає бота після завантаження сервера й відновлює процес після збою.

1. На VPS із systemd, Git і Python 3.11+ підготуйте сервіс. Команди розраховані на Debian або Ubuntu.

   ```sh
   sudo git clone https://github.com/Quz1ro/tech-news-telegram-bot.git /opt/tech-news-telegram-bot
   sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin tech-news
   sudo install -m 0644 /opt/tech-news-telegram-bot/deploy/tech-news-telegram-bot.service /etc/systemd/system/
   sudo install -d -m 0700 -o tech-news -g tech-news /var/lib/tech-news-telegram-bot
   sudo touch /etc/tech-news-telegram-bot.env
   sudo chmod 0600 /etc/tech-news-telegram-bot.env
   sudoedit /etc/tech-news-telegram-bot.env
   ```

   У файлі вкажіть токен і цільовий чат. GitHub Secrets на VPS автоматично не копіюються.

   ```dotenv
   TELEGRAM_BOT_TOKEN=токен_від_BotFather
   TELEGRAM_CHAT_ID=ідентифікатор_чату
   ```

   Перевірте доступ до джерел без надсилання.

   ```sh
   sudo -u tech-news /usr/bin/python3 /opt/tech-news-telegram-bot/bot.py --dry-run
   ```

2. Якщо бот уже працював на GitHub Actions, вимкніть workflow **IT Новини** через меню **⋯ → Disable workflow** на сторінці Actions. Дочекайтеся завершення активного запуску. Після цього один раз перенесіть історію з гілки `bot-state`, щоб VPS продовжив із наявного списку надісланих матеріалів.

   ```sh
   sudo git -C /opt/tech-news-telegram-bot fetch origin bot-state
   saved_state=$(mktemp)
   sudo git -C /opt/tech-news-telegram-bot show FETCH_HEAD:state.json > "$saved_state" &&
     sudo install -m 0600 -o tech-news -g tech-news "$saved_state" /var/lib/tech-news-telegram-bot/state.json
   rm -f "$saved_state"
   ```

   Якщо бот іще нічого не надсилав і гілки `bot-state` немає, перенесення можна пропустити.

3. Запустіть сервіс і перевірте журнал.

   ```sh
   sudo systemctl daemon-reload
   sudo systemctl enable --now tech-news-telegram-bot
   sudo journalctl -u tech-news-telegram-bot -n 30 --no-pager
   ```
