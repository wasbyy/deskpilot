<p align="center">
  <img src="docs/assets/banner.jpg" alt="DeskPilot — быстрый Computer Use для ИИ-агентов без видеокарты" width="100%">
</p>

<p align="center">
  <a href="https://github.com/wasbyy/deskpilot/actions/workflows/ci.yml"><img src="https://github.com/wasbyy/deskpilot/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white" alt="Windows 10/11">
  <img src="https://img.shields.io/badge/MCP-stdio%20%2F%20zero--deps-10B981" alt="MCP Native">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"></a>
</p>

<p align="center">
  <b>Быстрый Computer Use для ИИ-агентов без видеокарты</b> — закрепи агента за одним монитором, пока сам работаешь на соседних, либо управляй изолированным VNC-экраном, вообще не трогая свою мышь.
</p>

<p align="center">
  <a href="README.md">English README</a> ·
  <a href="#быстрый-старт-за-минуту">Быстрый старт</a> ·
  <a href="#замеры">Замеры</a> ·
  <a href="docs/architecture.md">Архитектура</a> ·
  <a href="docs/mcp-setup.md">Подключение MCP</a> ·
  <a href="CHANGELOG.md">История версий</a>
</p>

---

## Какую проблему решает DeskPilot

Обычные скрипты-кликеры для ИИ-агентов быстро ломаются на живом рабочем компьютере: отбирают мышь у человека, путают координаты на мониторах с разным масштабом (`175%` + `100%`), тратят десятки секунд на пересылку полных скриншотов в модель и слепо тыкают по опасным кнопкам, если программа подвисла.

DeskPilot закрывает эти проблемы на **обычном ноутбуке без дискретной видеокарты NVIDIA** (без PyTorch, без CUDA и без тяжёлых локальных нейросетей):

| Возможность | Как это работает в жизни |
|---|---|
| **Периметр одного монитора и защита курсора** | Закрепи агента за одним экраном (`left`, `center` или `right`) и спокойно работай на остальных. Клики за пределы монитора блокируются, а при движении твоей мыши пачка команд сразу останавливается (`USER_INTERRUPTED`). |
| **Нативное управление окнами Windows** | Читает кнопки и поля напрямую через системный интерфейс (**35 мс**, **0 скриншотов**) и нажимает их в фоне без сдвига курсора. Сам пробуждает скрытое дерево у приложений на браузерном движке и умеет снимать перекрытые окна без вывода на передний план. |
| **Точное зрение там, где нет дерева кнопок** | Для нестандартных окон и удалённых экранов: двуязычное чтение текста RU+EN в памяти (`RapidOCR` + `OpenVINO`), поиск бессловесных иконок без ручных шаблонов и режим `ground` с мини-метками и координатной линейкой. |
| **Проверяемые пачки вместо десяти ходов модели** | Выполняет цепочку действий за один вызов с быстрыми проверками до и после шага, адаптивным ожиданием затихания экрана, журналом необратимых кнопок (запрет двойного нажатия) и компактным отчётом о сбое с вырезом проблемной зоны. |
| **Изолированный виртуальный экран VNC** | Подключается к любому VNC-серверу в совместном режиме (`shared=1`, живое окно просмотра остаётся открытым), сжимает кадры без потерь **в 87,7×**, получает обновления пушем и вообще не касается основной мыши. |

---

## Как это устроено

```mermaid
flowchart LR
    LLM["ИИ-агент (Claude / Cursor / Codex / свой)"]
    MCP["DeskPilot MCP / CLI"]
    W1["Обычные окна Windows\nCOM UIA (35 мс) · 0 скриншотов"]
    W2["Холсты и Electron\nДвуязычный OCR + поиск иконок"]
    W3["Изолированный VNC\nСжатие ZRLE (87,7×) · Пуш кадров"]
    SAFE["Движок проверяемых пачек\npre/post проверки · WAL · SQLite граф"]

    LLM --> MCP --> SAFE
    SAFE --> W1
    SAFE --> W2
    SAFE --> W3
```

### Пример трёхслойного режима `ground` (`desktop_ground` / `vnc_ground`)

Когда программа скрывает структуру своих кнопок, `ground` объединяет двуязычный текст, найденные без шаблонов иконки и вынесенные за угол мини-метки (чтобы цифра оставляла саму иконку полностью открытой) вместе с координатной линейкой по краям:

<p align="center">
  <img src="docs/assets/ground_demo.png" alt="Пример режима ground в DeskPilot с линейкой координат и мини-метками иконок" width="88%">
</p>

---

## Замеры

Снято на ноутбуке **Intel Core Ultra 5 125H** (**без видеокарты NVIDIA**, 3 монитора `175% / 175% / 100%`, Python 3.13.2). Методика и сырые JSON-файлы лежат в [benchmarks/RESULTS.md](benchmarks/RESULTS.md).

<p align="center">
  <img src="docs/assets/benchmark_chart.png" alt="График замеров DeskPilot v0.2" width="100%">
</p>

| Проверка | База | **DeskPilot v0.2** | Итог |
|---|---:|---:|---|
| **Живой прогон формы с моделью** *(одна быстрая модель)* | 287,6 с *(64 вызова, 15 скринов)* | **22,1 с** *(5 вызовов, 0 скринов)* | **в 13,0× быстрее** *(4–6× даже на 1 мониторе)* |
| **Чтение дерева кнопок Windows** | 82,0 мс *(v0.1 PowerShell)* | **35,0 мс** *(COM MTA)* | **в 2,34× быстрее** (`<1 мс` список окон) |
| **Накладные расходы пачки** *(сверх 1,2 с таймера формы)* | 785 мс *(7 шагов)* | **439 мс** *(8 шагов)* | **в 1,79× ниже** |
| **Синтетический smoke-тест OCR** *(RU+EN, 96/175%, свет/тьма)* | 34,01% ошибок / 66,7% BBox *(WinRT en)* | **4,76% ошибок / 100,0% BBox** *(RapidOCR OV)* | **в 7,1× меньше ошибок** *(100% иконок)* |
| **20-карточный тест зрения** *(100 строк RU+EN, 40 иконок)* | 47,73% *(WinRT en)* / 25,44% *(ru)* | **1,98% ошибок / 100% BBox / 100% иконок** | **166 мс p50** *(2,92% на живом тёмном холсте)* |
| **Сложный 5-фазный стенд** *(модалка, перекрытие, сдвиг, холст)* | Слепые клики | **5/5 фаз пройдены (`100%`)** | 0 нарушений периметра |
| **Полный кадр VNC `1665×986`** *(тестовый сервер)* | 6,57 МБ *(Raw)* | **74,8 КБ** *(ZRLE без потерь)* | **в 87,7× меньше трафика** |
| **Стресс-тест пачки** *(внезапная модалка / опасная кнопка)* | Слепая пачка | **10/10 стопов / 0 ложных повторов** | Безопасная остановка |

> **Честные ограничения:**
> - **Сайты в браузере:** для обычных сайтов прямой браузерный MCP быстрее (**2 мин 08 с** против **2 мин 50 с** через интерфейс Windows). DeskPilot создан для **программ Windows**, закрытых холстов/Electron и **изолированных VNC-экранов**.
> - **Скорость и точность OCR:** двуязычный `RapidOCR` занимает ~**183–203 мс** на вырез на процессоре (на OpenVINO в **5,4×** быстрее ONNXRuntime с его `993 мс`) ради точного чтения кириллицы и латиницы. Для сверхлёгких английских проверок (~19 мс) достаточно задать `DESKPILOT_OCR_BACKEND=winrt`.

---

## Быстрый старт за минуту

**Требования:** Windows 10/11, Python 3.10+.

```powershell
git clone https://github.com/wasbyy/deskpilot.git
cd deskpilot

# Базовая установка (COM UIA, резервный WinRT OCR, OpenCV-иконки, ZRLE VNC, MCP)
pip install -e .

# Рекомендуемый набор: двуязычный RU+EN RapidOCR + движок OpenVINO
pip install -e ".[vision]"
```

### Подключение к любому MCP-клиенту (Claude Desktop, Cursor, Antigravity, Windsurf)

```json
{
  "mcpServers": {
    "deskpilot": {
      "command": "deskpilot",
      "args": ["mcp", "--backend", "desktop"]
    }
  }
}
```

Для работы сразу с окнами Windows и виртуальным экраном VNC замени `"desktop"` на `"both"`. Все переменные окружения и автозапуск собраны в [docs/mcp-setup.md](docs/mcp-setup.md).

### Короткие примеры из консоли

```powershell
# Закрепить агента за правым монитором и прочитать элементы окна без скриншота
deskpilot desktop screens
deskpilot desktop scope --display right
deskpilot desktop tree --window "Notepad"

# Трёхслойный разбор сложного окна (элементы + двуязычный текст + иконки)
deskpilot desktop ground --window "MyApp"

# Выполнить проверяемую пачку шагов с предусловиями и журналом WAL
deskpilot desktop batch --file examples/batch_form_example.json

# По желанию: включить автозапуск фонового сервиса при входе в Windows
deskpilot daemon autostart-install --mode desktop
```

---

## Инструменты MCP

- **Обычный Windows (`desktop_*`):** `desktop_screens`, `desktop_set_scope`, `desktop_windows`, `desktop_tree`, `desktop_click_element`, `desktop_set_value`, `desktop_ocr`, `desktop_ground`, `desktop_diff_crop`, `desktop_click_text`, `desktop_wait`, `desktop_icon`, `desktop_input`, `desktop_route`, `desktop_batch`.
- **Изолированный VNC (`vnc_*`):** `vnc_status`, `vnc_ocr`, `vnc_ground`, `vnc_diff_crop`, `vnc_click_text`, `vnc_wait`, `vnc_icon`, `vnc_input`, `vnc_route`, `vnc_batch`.

Готовый шаблон правил для агента: [examples/skill_template.md](examples/skill_template.md).

---

## Безопасность, тесты и лицензия

- Оба фоновых сервиса слушают исключительно `127.0.0.1` и защищены случайным токеном `X-Token`.
- Окна ввода паролей и оплаты автоматически исключаются из кэша маршрутов.
- **Чистый код под лицензией MIT** — сторонние веса под AGPL в репозиторий не включены (свой ONNX-детектор иконок подключается опционально через `DESKPILOT_ICON_MODEL`).

```powershell
pytest -v
ruff check src tests benchmarks
python benchmarks/run_v2_verification.py
```

Подробная история релизов — в [CHANGELOG.md](CHANGELOG.md). Лицензия: [MIT](LICENSE).
