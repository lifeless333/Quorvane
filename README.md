# Quorvane

Quorvane — прототип рынка вычислительных мощностей. Заказчик резервирует **VCT (Verified Compute Token)**, координатор делит задачу на блоки, а исполнители получают тестовые VCT после проверки результатов.

Демо 1.0.7 запускается на одном ноутбуке. Вычислители работают отдельными процессами. Локальная цепочка Genesis записывает фиксацию, запрос проверки и выплату. В ней один доверенный производитель блоков PoA и один доверенный проверяющий. Режим VP-2 пересчитывает выборку, поэтому доверие к проверяющему и полнота выборки остаются исследовательскими ограничениями.

[Документация проекта](docs/README.md) включает разбор реализации, сценарий демо, замеры, Whitepaper, спецификацию и исходное ТЗ Genesis.

## Запуск на Windows

Из корня репозитория в PowerShell. Нужен Python 3.12 x64 с Tkinter.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -e .
.\.venv\Scripts\python.exe -m vectra.parallel_pilot
```

В окне нажмите **«Сценарий защиты»**, затем **«Запустить»**. Программа разделит 9 строк встроенного CSV между тремя исполнителями и сымитирует остановку первого. После переназначения пересчитает 3 из 9 строк и выплатит исполнителям 82,8 тестовых VCT. Состояние прогона хранится в `run/settlements`.

Тот же сценарий в терминале и запуск тестов.

```powershell
.\.venv\Scripts\python.exe -m vectra.parallel_pilot --numeric-csv pilot-assets/example-numbers.csv --workers 3 --verification VP2 --budget 90 --simulate-failure
.\.venv\Scripts\python.exe -m pytest -q
```

## Профиль изображений

Для классификации изображений установите ONNX Runtime и скачайте MobileNetV2 из ONNX Model Zoo в `pilot-assets/model.onnx`. Профиль CSV запускается со встроенным примером.

```powershell
.\.venv\Scripts\python.exe -m pip install onnxruntime==1.32.0
$modelUrl = 'https://media.githubusercontent.com/media/onnx/models/main/validated/vision/classification/mobilenet/model/mobilenetv2-12.onnx'
Invoke-WebRequest -Uri $modelUrl -OutFile 'pilot-assets/model.onnx'
Get-FileHash 'pilot-assets/model.onnx' -Algorithm SHA256
```

Ожидаемый SHA-256 — `c0c3f76d93fa3fd6580652a45618618a220fced18babf65774ed169de0432ad5`. Приложение сверяет этот хеш при запуске задачи с изображениями. В форме выберите **«Изображения · MobileNetV2»** и от 2 до 32 PNG или JPEG. Перечень классов и лицензия ONNX Model Zoo находятся в `pilot-assets`. [Исходная модель](https://github.com/onnx/models/blob/main/validated/vision/classification/mobilenet/model/mobilenetv2-12.onnx), [порядок классов](https://github.com/onnx/models/blob/main/validated/vision/classification/synset.txt).

## Исходники

| Путь | Назначение |
|---|---|
| `src/vectra/pilot_window.py` | Интерфейс демо и управление прогоном |
| `src/vectra/parallel_pilot.py` | Координатор, процессы, восстановление и проверка результатов |
| `src/vectra/batches.py` | Разбиение задания и переходы состояний пакета |
| `src/vectra/proof.py` | Выборка, дерево Меркла и пути подтверждения |
| `src/vectra/pilot_chain.py` | Запись фиксации, запроса проверки и расчёта в Genesis |
| `src/vectra/core.py`, `api.py`, `store.py` | Правила цепочки, API узла и хранение состояния |
| `tests/`, `fixtures/` | Тесты протокола и контрольные данные |

Имя Python-пакета `vectra` сохранено для совместимости с командами запуска.
