# Мультимодальные компоненты Windows x64

Для сборки используются Python 3.12 и PyInstaller. Версии пакетов закреплены в pyproject.toml. Проверены метаданные установленных wheels, загрузка библиотек и запуск в frozen Core. Оригинальные уведомления из dist-info включаются через --copy-metadata в каталог Core.

| Компонент | Версия | Условия и происхождение |
|---|---|---|
| [tesserocr](https://pypi.org/project/tesserocr/2.13.0/) | 2.13.0 | MIT, CPython 3.12 win_amd64. В составе wheel поставляются tesserocr.libs и лицензии .wheel-licenses |
| [Tesseract](https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE) | 5.5.4 | Apache-2.0. Движок вызывается через Python-привязку без shell и системного EXE |
| [Leptonica](https://github.com/DanBloomberg/leptonica) | 1.87.0 | BSD-style, динамическая библиотека wheel вместе с кодеками и собственными уведомлениями |
| [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast/tree/87416418657359cb625c412a48b6e1d6d41c29bd) | 8741641 | [Apache-2.0](https://github.com/tesseract-ocr/tessdata_fast/blob/main/LICENSE), rus и eng. Ориентация выбирается сравнением вариантов без osd |
| [Pillow](https://pypi.org/project/Pillow/) | 13.0.0 | MIT-CMU |
| [pypdfium2](https://pypi.org/project/pypdfium2/) | 5.15.2 | Apache-2.0 / BSD-3-Clause, PDFium и включённые компоненты имеют отдельные лицензии в wheel. Используется Windows x64 pdfium.dll |
| [openpyxl](https://pypi.org/project/openpyxl/) | 3.1.5 | MIT |
| [et-xmlfile](https://pypi.org/project/et-xmlfile/) | 2.0.0 | MIT |
| [defusedxml](https://pypi.org/project/defusedxml/) | 0.7.1 | PSFL |

Контрольные суммы SHA-256 проверяются в perception.ocr_info при сборке и использовании OCR.

- eng.traineddata — 7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2
- rus.traineddata — e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225

Зависимости Tesseract сохраняют исходные DLL, в том числе libiconv с лицензией LGPL. Уведомления и лицензии доступны в tesserocr-2.13.0.dist-info/licenses. Исходные пакеты доступны через [репозиторий сборки tesserocr](https://github.com/sirfz/tesserocr) и [GNU libiconv](https://ftp.gnu.org/pub/gnu/libiconv/). При смене wheel следует заново проверить состав, лицензии и соответствующие исходники зависимостей.

Большие модели и их лицензии в Setup не входят. Пользователь выбирает модель в локальном Runtime и принимает условия её поставщика.
