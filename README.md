# PrintBridge — аналог ForgeBridge (локальный 3MF-конвертер)

Конвертирует 3MF-проекты Bambu Studio / OrcaSlicer (MakerWorld, Creality Cloud,
Meshy …) и PrusaSlicer (Printables) в проекты для Flashforge:
AD5X, Adventurer 5M / 5M Pro, Creator 5 / 5 Pro. Чистая реализация по открытым
правилам (how-it-works): чужой код/дизайн не копировались, только поведение.

## Запуск

```bash
cd ~/project/forgebridge-clone
python3 server.py --port 8099
# http://127.0.0.1:8099/  — лендинг
# http://127.0.0.1:8099/app — конвертер
```

Зависимостей нет — только стандартная библиотека Python 3.

## Как работает конвертация (`converter.py`)

1. **Детект исходника**: `Metadata/project_settings.config` → Bambu/Orca;
   `Metadata/*.ini`/`*slic3r*` → Prusa; иначе — голая геометрия.
2. **KEEP** — качество автора: слои, инфилл (% и рисунок), стенки, верх/низ,
   шов, поддержки, elephant foot, температуры, цвета. Геометрия `3D/*`,
   покраска и превью копируются побайтово.
3. **RENAME** — `prime_tower_*` → `wipe_tower_*` и др. (словарь `RENAMES`).
4. **REPLACE** — машинный блок из официального профиля принтера:
   `printer_model`, `printer_settings_id`, `printable_area/height`,
   `nozzle_diameter`, `print_compatible_printers`; G-code удаляется
   (его даёт профиль принтера в слайсере).
5. **DROP** — скорости/ускорения/jerk (кинематика чужого принтера),
   AMS/камера, Bambu-метаданные.
6. **FIX** — `-1` (automatic: `raft_first_layer_expansion`,
   `support_wall_count`, `tree_support_wall_count`) → валидные значения для
   Flash Studio; `filament_settings_id @BBL…` → `Generic <TYPE> @System`
   (выживает при смене принтера); неиспользуемые слоты филамента вычищаются,
   `filament_maps` пересчитываются; башня очистки гаснет при одном цвете;
   нарисованные поддержки при выключенной генерации — включают её;
   координаты объектов сдвигаются в систему плиты целевого принтера.
7. Prusa-проекты переводятся поключно таблицей `PRUSA_MAP`.

Отчёт: `source_format`, `printer`, `notices[]` (что сделано и почему).

## Проверка

```bash
python3 tests/test_converter.py   # 5 тестов: детект, конвертация, все принтеры,
                                  # наличие пресетов в установленном OrcaSlicer
```

Проверено на реальных файлах: Bambu A1 (20 МБ, <1 с), Bambu P2S (срабатывают
`-1`-фиксы), мультитрим 8→1 слот по `filament_map`, рецентровка −18 мм (256→220).
Имена `printer_settings_id` и `Generic * @System` сверены с кэшем профилей
OrcaSlicer 2.5.2 — слайсер найдёт их без «profile not found».
Финальное открытие — в слайсере: **Файл → Открыть проект** (не drag-n-drop).

Лимиты MVP: анонимно — 100 МБ, результат в памяти 1 час, без аккаунта.
Free с аккаунтом: 3 скачивания/месяц, история, катушки, пресеты.
Pro (`python3 server.py --make-pro email`): 300 МБ, >4 цветов с паузами
(`single_extruder_multi_material`), 50 скачиваний/день.

## Pro-компоненты (все работают локально)

- `server.py` — аккаунты (email+пароль, pbkdf2, сессии cookie + `X-Token`),
  квоты Free/Pro, история с миниатюрами (`/api/history`),
  My Filaments: катушки + слоты (`/api/spools`, `/api/slots`,
  конвертация с `?use_spools=1`), пресет процесса (`/api/preset/<tok>` —
  настройки автора как Orca-пресет), батч (несколько файлов в `/app`).
- `extension/` — MV3 для Chrome/Edge/Brave/Opera (+Firefox с оговорками):
  перехват скачанных .3mf → конвертация → файл рядом с оригиналом.
- `plugin/printbridge.py` — нативная вкладка OrcaSlicer (Pages API, PEP 723):
  ставится в `~/.config/OrcaSlicer/orca_plugins/printbridge/`.
- `watcher.py` — следит за папкой (по умолчанию ~/Загрузки), конвертирует
  новые .3mf, опционально открывает в OrcaSlicer.

## Проверка

```bash
python3 tests/test_converter.py   # 9 тестов движка (включая 3D-превью)
python3 plugin/test_plugin_stub.py # 4 теста плагина (стаб модуля orca)
node --check extension/background.js extension/options.js
```

## 3D-визуализация (`preview.py`, Three.js во фронте)

Превью исходника появляется **сразу после загрузки файла**, не дожидаясь
конвертации (`POST /api/preview-upload` — без квоты и аккаунта). После
конвертации кнопка **3D** показывает модель как она встанет на плиту
целевого принтера. Многоплитные проекты — с табами плит («гоат», «гоат+дерево»…).
Вьювер как плита слайсера: камера кадрирует модель (плита видна вокруг),
Z-up орбита, тени, виды (изо/сверху/спереди/сбоку), каркас, автовращение,
габариты. Геометрия — до 150k треугольников на плиту. Endpoint `GET /api/preview/<tok>` (те же права, что
скачивание, квоту не тратит). Three.js r147 завендорен в `web/assets/` —
интернет не нужен.
