# Оттиск Фото / Ottisk Photo 2.2.0

## 2.2.0

- Вкладка «Фото» удалена: все её функции, включая профиль ICC, масштабирование, применение кадрирования ко всем и размер PDF, перенесены в панель над предпросмотром. Старые проекты с выбранной вкладкой «Фото» открываются на вкладке «Макет».

## 2.1.0

- Частые действия с фотографией доступны над предпросмотром; цвета кнопок помогают различать инструменты и активный режим.
- Для PrintFab в режиме управления цветом драйвером отключается Windows ICM; при управлении цветом приложением допускается резервный режим ICM OFF. В PrintFab выберите sRGB для управления драйвером либо отключите его цветокоррекцию для управления приложением. Проверьте цвет пробным отпечатком.

## 2.0.0 — Русский

- Справа появились вкладки **Макет, Фото, Цвет и Метки**. Двойной щелчок по снимку на листе открывает кадрирование. Один щелчок меняет выбор, оставляя текущий инструмент открытым.
- Язык, единицы и параметры импорта находятся в «Настройках». По умолчанию новые растровые изображения переводятся в sRGB, относительный колориметрический режим, с компенсацией точки чёрного. Можно сохранить встроенный профиль, выбрать Display P3, Adobe RGB (1998), ProPhoto RGB или загрузить совместимый RGB ICC/ICM.
- Новые тени и светлые участки учитывают соседние пиксели. Чёрные и белые меняют края тонального диапазона. Для восстановленных ненулевых настроек старой версии сохранён прежний алгоритм до сброса коррекции.
- Кривые и коррекция доступны в одной вкладке. Переключение области редактирования не стирает индивидуальные правки.
- Поля драйвера больше не заменяют пользовательские: для каждой стороны выбирается большее значение. Для совмещения оборота может потребоваться симметричный запас.
- Исправлено отображение размеров из PDF, добавлен допуск 0,005 мм при расчёте вместимости. Схема подрезки использует геометрию вывода.

**Обновление.** Распакуйте полный архив Windows x64 либо замените EXE рядом с совместимой папкой import-module. Изменения политики импорта не применяются к старым файлам без явной команды. Пользовательские профили должны оставаться доступными по исходному пути. Вывод и коррекция используют общее представление sRGB. Это не модуль цветопробы или HDR-печати.

## English

- **Layout, Photo, Colour and Marks** now have separate tabs. Double-click a photo on the sheet to edit its crop; single-click to change the selection without leaving the current tool.
- Settings now includes language, units and input colour management. New images default to sRGB with relative colorimetric intent and black point compensation. Preserve embedded profiles, choose Display P3, Adobe RGB (1998) or ProPhoto RGB, or load a compatible RGB ICC/ICM.
- Shadows and highlights respond to local luminance. Blacks and whites control the ends of the tonal range. Restored non-zero legacy tone adjustments retain their previous rendering until reset.
- Switching between global and individual editing keeps photo overrides. Curves and adjustments share the same inspector.
- Manual margins remain editable. The larger of the manual and hardware margins applies per edge, with extra registration clearance for duplex output when necessary.
- PDF size presentation and grid tolerances have been corrected. The marks diagram uses the actual output geometry.

**Upgrade.** Extract the full Windows x64 ZIP, or replace the EXE beside a compatible import-module directory. Apply new input policies explicitly to existing files. Keep custom profile files at their original paths. Corrections and output use a common sRGB representation. This is not a soft-proofing or HDR printing system.
