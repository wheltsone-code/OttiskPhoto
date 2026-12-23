Оттиск Фото {{VERSION}} / Ottisk Photo {{VERSION}} — Windows x64

2.2.0: все операции с фото находятся над предпросмотром; вкладка «Фото» удалена.
Для PrintFab
выберите sRGB, если цветом управляет драйвер; если цветом управляет приложение,
отключите цветокоррекцию в настройках PrintFab. Проверьте цвет пробной печатью.

Полностью распакуйте архив и запустите OttiskPhoto.exe. Сохраните всю папку
import-module рядом с EXE. Python, Illustrator, CorelDRAW и средства разработки
устанавливать не требуется. Все документы обрабатываются локально.

Версия 2.0.0: Макет, Фото, Цвет и Метки — отдельные вкладки. Для новых файлов
выберите рабочий профиль в настройках. Изменение политики существующих файлов
требует явного применения. Оригиналы не изменяются.
Версия 1.4.0: независимые области «Цвета» и «Кривых», отдельные поля
по сторонам листа и поле у корешка каждой страницы буклета. Сброс своей
кривой возвращает общую. «До» не меняет результат печати или экспорта PDF.

Версия 1.3.4: восстановлено управление цветом Canon/Windows при печати и после
начала каждой страницы. Для ICC-преобразования в программе повторная системная
коррекция остаётся выключенной. Для ручного дуплекса на фотобумаге доступны
отдельные проходы лицевых/оборотных сторон с выбором порядка оборотов.
HEIC с SDR NCLX без ICC преобразуется в sRGB; встроенный ICC имеет приоритет.
В драйвере выберите тип фактически используемой бумаги и подходящее качество.
Режим «Нет» в цветокоррекции драйвера используйте только с выходным ICC программы.
Подробности и границы проверки: PRINT_COLOR_REPORT.md.

Версия 1.3.3: упрощённое окно печати, автоматическое согласование 10×15 см / 4×6″,
аппаратные поля принтера и краткие сообщения вместо лишних подтверждений.
Точный размер фотографий сохраняется. Тип бумаги, качество и режим «Без полей»
выбираются в свойствах драйвера. Физическая печать в этом этапе не проверялась.

Новые возможности: независимые проекты во вкладках, общая очередь печати/PDF,
фоновый вывод, восстановление рабочей сессии. Ctrl+N/O/W/P, Ctrl+Tab/Shift+Tab.
В версии 1.3.1 добавлен TIFF (.tif/.tiff), включая отдельные элементы страниц.
16-битная серая шкала TIFF/PNG приводится к рабочим 8 битам без обрезания светов.
После подтверждения печати можно редактировать другие заказы и закрыть исходный
проект. Передача спулеру не означает подтверждение физического окончания печати.
Автоматическая повторная отправка после сбоя или перезапуска не выполняется.

Extract the whole archive and run OttiskPhoto.exe. Keep import-module beside it.
Version 2.0.0: Layout, Photo, Color and Marks tabs, local tone mapping and ICC
import preferences. Apply new settings explicitly to existing project files.
Version 1.4.0 separates color and curve scopes and adds individual sheet margins
and a booklet inner margin. Resetting a photo curve restores inheritance.
Version 1.3.3 simplifies printing, matches 10×15 cm / 4×6 inch photo paper,
and reads hardware margins without extra confirmations. Exact photo sizes are
preserved. Select media, quality and borderless mode in driver properties.
Physical printing was not tested in this update. See OPERATOR_PRINT_REPORT.md.
Version 1.3.4 restores driver colour management before printing and on each page,
while keeping the application-output-ICC path free of a second system transform.
Manual photo-paper duplex uses separate front/back passes with selectable order.
SDR HEIC NCLX profiles without ICC are converted to sRGB; embedded ICC takes priority.
Select the actual paper type and quality in driver properties. Use driver colour
correction None only when applying an output ICC in the application.
See PRINT_COLOR_REPORT.md for evidence and physical-print verification limits.
Independent project tabs, asynchronous printing/PDF, output queue and session
recovery are included. Submission to the spooler does not confirm physical print
completion. Print jobs are never replayed automatically after an error/restart.
Version 1.3.1 adds TIFF, including multipage frames. Unsigned 16-bit grayscale
TIFF/PNG is mapped to the 8-bit working pipeline without clipping highlights.

See TIFF_REPORT.md and MULTIPROJECT_REPORT.md for measurements, checks and
remaining hardware/clean-Windows limitations. No physical test jobs were sent.
Word is not supported.

Vector runtime is unchanged from 1.2.0: Inkscape 1.4.2 and Ghostscript 10.08.0.
Preserve all included upstream licenses/notices. Corresponding main-program
source archives: OttiskPhoto-1.2.0-Converter-Sources.zip from the same release
source as the original module. Review third-party source/build requirements
before further redistribution. VECTOR_STAGE_REPORT.txt is a historical report;
its pending-publication statements describe the earlier vector development stage.
SVG/AI/EPS/CDR import has converter/version/font limitations. Full AI/CDR coverage
is not claimed. Verify imported fonts, effects, sizes and page counts.
