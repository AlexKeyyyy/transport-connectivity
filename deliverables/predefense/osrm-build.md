# Подготовка автомобильного графа OpenStreetMap для OSRM

Эксперимент использует полный снимок OpenStreetMap для России из каталога
[OpenStreetMap France](https://download.openstreetmap.fr/extracts/).
Профиль `car.lua` определяет, какие объекты снимка входят в автомобильный граф, и назначает им веса.
Снимок — источник геометрии и атрибутов дорожной сети. Веса относятся к модели OSRM.

## Исходный снимок

| Поле | Значение |
|---|---|
| Файл у источника | [russia-latest.osm.pbf](https://download.openstreetmap.fr/extracts/russia-latest.osm.pbf), сохранённая версия |
| Дата данных в PBF | 19 ноября 2026 года, 00:59:40 UTC |
| Номер репликации | 7378746 |
| Размер скачанного PBF | 4 650 608 493 байта (4,65 ГБ, 4,33 ГиБ) |
| MD5 | `b2be7e7a85d430e984fb798d5dfb7391` |
| SHA-256 | `648fee37a4903a13b4ef8309be07e4daca7a6e44095b1865f6ec55314f2fa99f` |

MD5 совпал с [контрольной суммой источника](https://download.openstreetmap.fr/extracts/russia.osm.pbf.md5).
Время и номер репликации совпали с [состоянием снимка](https://download.openstreetmap.fr/extracts/russia.state.txt).
Адрес `latest` обновляется. Повтор эксперимента использует сохранённый PBF с указанным SHA-256.
Исходные байты, служебные копии и графы лежат вне Git.
Данные предоставлены [участниками OpenStreetMap по ODbL 1.0](https://www.openstreetmap.org/copyright).

## Среда и проверка

Рабочая станция Windows 11 с Core i5-12400F и 31,84 ГиБ физической памяти.
Docker Desktop с Linux/WSL2 предоставил 15,54 ГиБ оперативной памяти.
Предобработка запущена на восьми потоках. Время — от запуска процесса утилиты OSRM
до завершения, пиковая память — максимальный размер резидентного набора процесса
по `/usr/bin/time -v`. Таблица показывает только время команд OSRM.

| Этап | Время, с | Пик RSS, ГиБ |
|---|---:|---:|
| `osrm-extract` | 555,43 | 14,85 |
| `osrm-partition` | 193,96 | 7,03 |
| `osrm-customize` | 30,89 | 5,55 |
| `osrm-routed --trial` | 0,02 | 0,01 |

OSRM прочитал 603 541 034 узлов, 53 070 879 линий и 72 884 отношений OSM.
Граф с учётом направлений и поворотов содержит 21 921 568 узлов и 43 022 095 рёбер.
Утилита также сообщила о 40 627 994 дорожных сегментах этого представления.
Подготовлено 26 файлов OSRM общим объёмом 8 191 678 984 байт.
`osrm-routed --trial` успешно открыл граф в режиме MLD и завершился с кодом 0.

В журнале настройки есть предупреждения о недостижимых граничных вершинах ячеек. Достижимость пар городов будет проверена при построении матрицы.

## Воспроизведение

Требуется исходный PBF с тем же SHA-256 и Docker с достаточным запасом памяти и диска.
Команды для Bash. Поместите проверенный файл рядом со сценарием под именем `russia.osm.pbf`.

```bash
set -euo pipefail

printf '%s  %s\n' \
  648fee37a4903a13b4ef8309be07e4daca7a6e44095b1865f6ec55314f2fa99f \
  russia.osm.pbf | sha256sum -c

image=ghcr.io/project-osrm/osrm-backend@sha256:729461bcc9ae9e6aafa92c0f93db9b060a32e85d5e72092c01ae4a4a9f1eb564
volume=tc-osrm-russia-reproduction
docker volume create "$volume"
docker run --rm --network none \
  --mount "type=bind,source=$PWD,target=/input,readonly" \
  --mount "type=volume,source=$volume,target=/data" \
  --entrypoint cp "$image" /input/russia.osm.pbf /data/russia.osm.pbf

run() {
  docker run --rm --network none \
    --mount "type=volume,source=$volume,target=/data" \
    --entrypoint /usr/bin/time "$image" -v "$@"
}

run osrm-extract -p /opt/car.lua -d 2026-11-19T00:59:40Z -t 8 /data/russia.osm.pbf
run osrm-partition -t 8 /data/russia.osrm
run osrm-customize -t 8 /data/russia.osrm
run osrm-routed --algorithm mld --mmap --trial -t 8 /data/russia.osrm
```

[Описание предобработки OSRM](https://github.com/Project-OSRM/osrm-backend#quick-start).
