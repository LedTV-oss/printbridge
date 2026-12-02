# PrintBridge — вкладка в OrcaSlicer

Нативный плагин (Python, Pages API): вкладка PrintBridge рядом с
Prepare/Preview — выбор принтера, выбор .3mf, конвертация через локальный
сервер, сохранение результата в ~/Загрузки.

## Установка

```bash
mkdir -p ~/.config/OrcaSlicer/orca_plugins/printbridge
cp printbridge.py ~/.config/OrcaSlicer/orca_plugins/printbridge/
```

Перезапустите OrcaSlicer, откройте вкладку **PrintBridge**.
API-токен — со страницы `/account` (поле запоминается в localStorage вкладки).

## Проверка без OrcaSlicer

```bash
python3 test_plugin_stub.py   # стаб embedded-модуля orca: регистрация,
                             # страница, convert-раундтрип, ошибки
```

## Примечание

Плагин не открывает результат в проекте автоматически (Host API не даёт
программно загрузить 3MF): сохраните файл и откройте через
**Файл → Открыть проект**. Это единственный ручной шаг.
