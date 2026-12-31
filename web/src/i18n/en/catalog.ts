/**
 * EN-словарь: серверные подписи — каталог нод, группы, слоты промтов, леджер.
 * Ключ — точный русский текст из UI/данных; перевод — английский.
 * Тела промтов сюда не входят: переводятся только названия/описания слотов.
 */

const en: Record<string, string> = {
  // ── Пресеты групп нод (GET /api/node-groups) ────────────────────────────
  "Сцены: веер агентов": "Scenes: agent fan-out",
  "4 GPT-агента (персонажи/мир/камера/действие) параллельно + сборщик сцен; после каждой ноды — её проверка (Ок/Не ок). Промты sd_* из 05_excel_gpt выставляются сразу. Нода стиль удалена.":
    "4 GPT agents (characters/world/camera/action) in parallel + scene assembler; each node is followed by its check (OK/Not OK). sd_* prompts from 05_excel_gpt are applied immediately. The style node has been removed.",
  "Сцены: скелет + chrono_dyn": "Scenes: skeleton + chrono_dyn",
  "Скелет (нити/наследие) → персонажи/мир → действие (сцены+фазы) → камера (1 фаза=1 shot) → сборка. Промты sd_skeleton + sd_*_chrono_dyn. Нода стиль удалена.":
    "Skeleton (threads/legacy) → characters/world → action (scenes+phases) → camera (1 phase = 1 shot) → assembly. Prompts sd_skeleton + sd_*_chrono_dyn. The style node has been removed.",
  "Границы -> каркас -> шоты + QC": "Boundaries -> skeleton -> shots + QC",
  "Границы сцен -> каркас сцен -> шоты -> QC полей кадров -> стиль -> HTML-отчёт. Каркас — промт prompts/scene_design/scene_skeleton_agent.md, шоты и QC — templates/node_groups/script_frames_qc/. Площадки (зон) в группе нет.":
    "Scene boundaries -> scene skeleton -> shots -> frame-field QC -> style -> HTML report. Skeleton is the prompt prompts/scene_design/scene_skeleton_agent.md; shots and QC are templates/node_groups/script_frames_qc/. The group has no locations (zones).",
  "актуальный кинорежим": "current cinema mode",
  "Актуальный канвас кинорежима. Общая механика LLM: при непринятом ответе порция делится пополам до одной смысловой единицы; принятые части сохраняются и повторно не генерируются.":
    "Current cinema-mode canvas. Shared LLM mechanic: when a response is not accepted, the batch is split in half down to a single semantic unit; accepted parts are kept and not regenerated.",
  "Полный пайплайн: сценарий → публикация": "Full pipeline: script → publishing",
  "Все 26 нод проекта pavypvya: сценарий, plan_cinema (сцены/персонажи/каркас/диалоги/шоты/проверка шотов/фоны/стиль/правки/промты картинок/отчёт/проверка), предметы/герои/фоны, картинки/видео/озвучка/музыка/звуки/сборка/публикация. Без результатов работ.":
    "All 26 nodes of project pavypvya: script, plan_cinema (scenes/characters/skeleton/dialogues/shots/shot check/backgrounds/style/edits/image prompts/report/check), items/characters/backgrounds, images/videos/voice-over/music/sounds/assembly/publishing. Without work results.",
  "Кино по плану": "Cinema per plan",
  "Ролик из project.general_plan без закадра: сцены по плану (код + GPT, проверку R-PLAN-COVER) → персонажи (R-CAST-DUP) → каркас сцен (Frame.attrs, voiceover_text=\"\") → диалоги (attrs[\"речь\"], R-DLG-FORM/SPEAKER) → локации (паспорта пространства, locations_passport_ru) → шоты (кадры, R-DLG-SHOT) → проверка шотов (аудит и HTML-отчёт) → фоны (читают кадры: Entity(background) f0N на повторяющиеся локации, у сцены attrs[\"фон\"], R-BG-REF) → QC (семантика + диалоги + фон) → стиль (код, лимит 4877) → отчёт. project_meta source_mode=plan, VO-проверки отключены (vo_mode=False). Вместе с script_frames_qc не ставится. Модель всех нод группы: gpt-6.1-sol-52pay, мышление medium.":
    "Video from project.general_plan without voice-over: scenes per plan (code + GPT, R-PLAN-COVER check) → characters (R-CAST-DUP) → scene skeleton (Frame.attrs, voiceover_text=\"\") → dialogues (attrs[\"speech\"], R-DLG-FORM/SPEAKER) → locations (space passports, locations_passport_ru) → shots (frames, R-DLG-SHOT) → shot check (audit and HTML report) → backgrounds (read frames: Entity(background) f0N for recurring locations, scene attrs[\"background\"], R-BG-REF) → QC (semantics + dialogues + background) → style (code, limit 4877) → report. project_meta source_mode=plan, VO checks disabled (vo_mode=False). Not installed together with script_frames_qc. Model of all nodes in the group: gpt-6.1-sol-52pay, reasoning medium.",
  "Приём сценария: старт 0–8 + картинки + проверка логики": "Script intake: start 0–8 + images + logic check",
  "Стартовая группа для приёма сценария в произвольной форме: 0 · Сценарий → 1 · Логика: приём и каркас → 2 · Диалоги → 3 · Персонажи → 4 · Предметы → 5 · Локации → 6 · Пространство → 7 · Шоты → 8 · Проверка. Камера (9) в группу не входит — решение пользователя 21.12.2026. Отдельная ветка, не заменяет старую цепочку pk_scenes → … → pk_logic. project_meta source_mode=plan. Дополнительно в группу входят три ноды генерации изображений из P7 «очередной тест 2»: Персонажи (hero, читает cast.json / Entity(character) от 3 · Персонажи), Предметы (items, item_descriptions / Entity(prop) от 4 · Предметы), Локации (locations, spatial-layout-v1.json / locations.json от 5 · Локации). Камера (9) по-прежнему не входит.":
    "Starter group for script intake in free form: 0 · Script → 1 · Logic: intake & skeleton → 2 · Dialogues → 3 · Characters → 4 · Items → 5 · Locations → 6 · Space → 7 · Shots → 8 · Check. Camera (9) is not part of the group — user decision 21.12.2026. A separate branch; it does not replace the old chain pk_scenes → … → pk_logic. project_meta source_mode=plan. The group additionally includes three image-generation nodes from P7 “next test 2”: Characters (hero, reads cast.json / Entity(character) from 3 · Characters), Items (items, item_descriptions / Entity(prop) from 4 · Items), Locations (locations, spatial-layout-v1.json / locations.json from 5 · Locations). Camera (9) is still not included.",

  // ── Подписи нод в пресетах групп (node.label) ────────────────────────────
  "GPT: персонажи": "GPT: characters",
  "GPT: мир": "GPT: world",
  "GPT: камера": "GPT: camera",
  "GPT: действие": "GPT: action",
  "Проверка: персонажи": "Check: characters",
  "Проверка: мир": "Check: world",
  "Проверка: камера": "Check: camera",
  "Проверка: действие": "Check: action",
  "GPT: сборка сцен": "GPT: scene assembly",
  "Проверка: сборка сцен": "Check: scene assembly",
  "GPT: скелет · нити": "GPT: skeleton · threads",
  "GPT: персонажи · chrono_dyn": "GPT: characters · chrono_dyn",
  "GPT: мир · chrono_dyn": "GPT: world · chrono_dyn",
  "GPT: действие · chrono_dyn": "GPT: action · chrono_dyn",
  "GPT: камера · chrono_dyn": "GPT: camera · chrono_dyn",
  "GPT: сборка · chrono_dyn": "GPT: assembly · chrono_dyn",
  "Границы сцен": "Scene boundaries",
  "Каркас": "Skeleton",
  "Шоты": "Shots",
  "GPT: QC кадров": "GPT: frame QC",
  "Отчёт: кадры": "Report: frames",
  "Сцены по плану": "Scenes per plan",
  "Диалоги": "Dialogues",
  "Проверка Шотов": "Shot check",
  "Целостность сценария": "Script integrity",
  "Задания целостности": "Integrity tasks",
  "Тема ролика": "Video topic",
  "Камера": "Camera",
  "Логика": "Logic",
  "Пространство": "Space",
  "Свет и эффекты": "Light & effects",
  "Локации со светом": "Locations with light",
  "Кадры со светом": "Shots with light",
  "Правки кадров": "Frame edits",
  "Фоны": "Backgrounds",
  "QC": "QC",
  "0 · Сценарий": "0 · Script",
  "1 · Логика: приём и каркас": "1 · Logic: intake & skeleton",
  "2 · Диалоги": "2 · Dialogues",
  "3 · Персонажи": "3 · Characters",
  "4 · Предметы": "4 · Items",
  "5 · Локации": "5 · Locations",
  "6 · Пространство": "6 · Space",
  "7 · Шоты": "7 · Shots",
  "8 · Проверка": "8 · Check",
  "9 · Проверка логики": "9 · Logic check",
  "Проверка логики": "Logic check",

  // ── Слоты промтов: только названия и описания (тела промтов не трогаем) ──
  "Промт сценария": "Script prompt",
  "Промт закадрового текста": "Voice-over prompt",
  "Промт разбивки": "Breakdown prompt",
  "Промт агента": "Agent prompt",
  "Промт сборщика": "Assembler prompt",
  "Формат аватара": "Avatar format",
  "Стиль аватара": "Avatar style",
  "Промт предмета": "Item prompt",
  "Стиль фонов": "Background style",
  "Промт режиссера": "Director prompt",
  "Промт картинок": "Image prompt",
  "Промт анимации": "Animation prompt",
  "Промт музыки": "Music prompt",
  "Настройки ноды": "Node settings",
  "Excel таблица": "Excel sheet",
  "Текст для GPT": "Text for GPT",
  "05_excel_gpt/sd_<агент>.md — файл подставляется по ноде":
    "05_excel_gpt/sd_<agent>.md — file selected per node",
  "Формат листа персонажа: turnaround / model sheet (16:9, белый фон, полный рост)":
    "Character sheet format: turnaround / model sheet (16:9, white background, full body)",
  "Визуальный стиль: подмешивается к формату аватара при сборке промта":
    "Visual style: mixed into the avatar format when the prompt is assembled",
  "STYLE-блок для фонов: тот же список, из которого выбирает нода «Стиль»":
    "STYLE block for backgrounds: the same list the “Style” node picks from",
  "prompts/10_music — инструкция для GPT по созданию промпта Suno":
    "prompts/10_music — GPT instructions for creating a Suno prompt",

  // ── Леджер: виды, статусы, источники и memo (дополнение к en/billing.ts) ──
  "Резерв снят": "Hold released",
  "Возврат": "Refund",
  "Корректировка": "Adjustment",
  "Начисление": "Accrual",
  "Обнуление": "Reset",
  "администратор": "administrator",
  "Пополнение криптой: {amount}, счёт {id}": "Crypto top-up: {amount}, invoice {id}",
  "— переплата, начислено по факту": "overpaid, credited as received",
  "шаг {step} не завершён ({error})": "step {step} did not finish ({error})",
  "Отмена генерации пользователем": "Generation canceled by user",
  "Сбой генерации ({error})": "Generation failed ({error})",
  "Сбой/отмена генерации {media}": "Generation failed/canceled: {media}",
  "Генерация {media} ({model})": "Generation {media} ({model})",
  "Сбой/отмена {provider} генерации {media}": "{provider} generation failed/canceled: {media}",
  "{provider} генерация {media} ({label})": "{provider} generation {media} ({label})",
  "Ошибка валидации модели": "Model validation error",
  "Активация купона {code}": "Coupon activation {code}",
  "Подписка {plan}": "Subscription {plan}",
  "бесплатный уровень: {step}": "free tier: {step}",
  "истёк срок резерва": "hold expired",
  "стартовый баланс при заведении учётки": "starting balance on account creation",
  "unpriced {n} из {total}, оценка каталога {usd} не списана":
    "unpriced {n} of {total}, catalog estimate {usd} not charged",
  "факт не записан, оценка {usd} не списана": "no actuals recorded, estimate {usd} not charged",

  // ── Механики проверки: заголовки групп (en/studio.ts) ────────────────────
  "Свои правила": "Custom rules",
  "ПРОВЕРЬ": "CHECK",
  "СВЕРКА КАДРОВ МЕЖДУ СОБОЙ (кадр 1 vs кадр 2)": "FRAME-TO-FRAME RECONCILIATION (frame 1 vs frame 2)",
  "СВЕРКА РАКУРСОВ МЕЖДУ СОБОЙ (avatar vs фронт/3/4/профиль/спина)":
    "ANGLE-TO-ANGLE RECONCILIATION (avatar vs front/3/4/profile/back)",
  "СВЕРКА ПАНЕЛЕЙ МЕЖДУ СОБОЙ": "PANEL-TO-PANEL RECONCILIATION",
  "СВЕРКА КАДРОВ ОДНОЙ СЦЕНЫ МЕЖДУ СОБОЙ (обязательно)":
    "FRAME-TO-FRAME RECONCILIATION WITHIN ONE SCENE (required)",
  "СВЕРКА КАДРА С ПАНЕЛЬЮ ЛИСТА": "FRAME-TO-SHEET-PANEL RECONCILIATION",

  // ── Пресеты групп: описания нод (node.description в графе проекта) ──────
  "Без GPT: выбранный styles/style_*.md дописывается после сцены к промту главного кадра (K1) и в image_prompt. Лимит 4877: режется сцена по предложению, стиль не режется никогда. Спецификация — templates/node_groups/plan_cinema/style_plan.md.":
    "No GPT: the selected styles/style_*.md is appended after the scene to the main frame prompt (K1) and to image_prompt. Limit 4877: the scene is truncated by sentence, the style is never truncated. Spec: templates/node_groups/plan_cinema/style_plan.md.",
  "Вход без LLM: сценарий в произвольной форме. Вставь текст в поле «Тема» (инспектор проекта справа) и сохрани — нода прочитает его как есть. Можно вставить рассказ, сценарий, синопсис, пересказ; длина не ограничена.":
    "Input without an LLM: a free-form script. Paste the text into the “Topic” field (project inspector on the right) and save — the node reads it as is. A story, screenplay, synopsis, or retelling can be pasted; length is unlimited.",
  "Генерация изображений": "Image generation",
  "Генерация клипов (Veo 8с; fallback Kling 5с)": "Clip generation (Veo 8s; fallback Kling 5s)",
  "Генерация референсов героев": "Character reference generation",
  "Готовый кадр из «Картинок» + актуальная локация со светом → тот же кадр с тем же светом и эффектами. Композиция и действие не меняются.":
    "A finished frame from “Images” + the current location with lighting → the same frame with the same lighting and effects. Composition and action stay unchanged.",
  "До Шотов: по каждому звену логики описать, где кто находится, позу, корпус, взгляд, руки и предметы — отдельно до и после. Использует только своё звено логики, без предыдущей сцены.":
    "Before Shots: for each logic link, describe who is where, pose, torso, gaze, hands, and objects — separately before and after. Uses only its own logic link, without the previous scene.",
  "ИИ-редактор сцен: роли, файлы со стрелок, сверка с диском. API без браузера. Пульт — меню V.":
    "AI scene editor: roles, files from edges, reconciliation with disk. API without a browser. Control panel — V menu.",
  "Кадры всех сцен (attrs[\"кадры\"]) → Entity(type=background, code=f0N) только для повторяющихся локаций: место, описание, свет, время, промт; у сцены attrs[\"фон\"] и у кадров фон_код. Правила объединения — в промте plan_backgrounds: кадры одной сцены с одной локацией = один фон, продолжение берёт прежний код, одиночное место карточки не заводит. Проверку R-BG-REF.":
    "Frames of all scenes → Entity(type=background, code=f0N) only for recurring locations: place, description, lighting, time, prompt; the scene gets a background attribute and frames get a background code. Merge rules are in the plan_backgrounds prompt: frames of one scene with one location = one background, a continuation takes the previous code, a one-off location does not create a card. Check R-BG-REF.",
  "Локация со светом и эффектами: базовый референс + актуальный профиль света. Базовое изображение локации не меняется.":
    "Location with lighting and effects: base reference + current lighting profile. The base location image stays unchanged.",
  "Локация, персонажи, предметы и логика → подробные пространственные кадры по каждому звену логики: до/после, где кто находится, поза, корпус, взгляд, руки и предметы. Использует только своё звено логики, без предыдущей сцены. Шоты и Камеру не меняет.":
    "Location, characters, objects, and logic → detailed spatial frames for each logic link: before/after, who is where, pose, torso, gaze, hands, and objects. Uses only its own logic link, without the previous scene. Does not change Shots or Camera.",
  "Нормализованные места всех сцен → Entity(type=background, code=f0N): место, описание, свет, время, промт; у каждой сцены attrs[\"фон\"] = f0N. Один фон на локацию. Промт plan_backgrounds. Проверку R-BG-REF.":
    "Normalized places of all scenes → Entity(type=background, code=f0N): place, description, lighting, time, prompt; each scene gets background = f0N. One background per location. Prompt plan_backgrounds. Check R-BG-REF.",
  "Один профиль света и средовых эффектов на локацию по паспорту локации, сценам и их логике. Пишет профиль в проект; картинок не генерирует.":
    "One lighting and environment-effects profile per location based on the location passport, scenes, and their logic. Writes the profile to the project; generates no images.",
  "План + сцены → единый реестр людей c01..: имя с ролью, внешность, одежда, характер, правила вариаций, voice_prompt. Пишется в Entity(character). Промт plan_cast. Код проверяет дубли проверкой R-CAST-DUP.":
    "Plan + scenes → a single cast registry c01..: name with role, appearance, clothing, personality, variation rules, voice_prompt. Written to Entity(character). Prompt plan_cast. Code checks duplicates with R-CAST-DUP.",
  "План + сцены → реестр предметов p01..: название, описание (форма, материал, цвет, приметы), кадры появления. Пишется в project.item_descriptions и Entity(prop). Промт plan_items.":
    "Plan + scenes → an item registry p01..: name, description (shape, material, color, distinguishing marks), appearance frames. Written to project.item_descriptions and Entity(prop). Prompt plan_items.",
  "План, размеченный кодом на P1..Pn (plan_scenes.num_plan_points) → сцены: номер, id_плана, место, событие, примечание. Промт plan_to_scenes. Код проверяет покрытие проверкой R-PLAN-COVER (один повтор), артефакт plan_scenes.json.":
    "Plan split by code into P1..Pn (plan_scenes.num_plan_points) → scenes: number, plan id, place, event, note. Prompt plan_to_scenes. Code checks coverage with R-PLAN-COVER (one retry), artifact plan_scenes.json.",
  "По логике (attrs[логика_сцены]), паспортам локаций и реестру предметов строит пространственные кадры «до/после» в attrs[пространственные_кадры] + space_frames.json. Переиспользует handler P7 под новым ключом.":
    "From logic, location passports, and the item registry, builds spatial before/after frames in the spatial frame attributes + space_frames.json. Reuses handler P7 under a new key.",
  "По сценам, речи, логике (единицы) и пространственным кадрам строит шоты в attrs[кадры] + shots.json. Переиспользует units-mode handler P7 под новым ключом.":
    "From scenes, speech, logic (units), and spatial frames, builds shots in the frame attributes + shots.json. Reuses the units-mode handler P7 under a new key.",
  "После «Отчёта»: проверяет и правит промт_картинки всех кадров сцены через apply-ops — мизансцена (кто где и кто перед кем), инварианты единого исходного фона сцены, камера и взгляд, запрет повторять исходный кадр фона, логика последовательности, планировка и движение. Кадры правятся последовательно 1→N. Меняет только промт_картинки. Промт shots_fix_plan_ru.":
    "After “Report”: checks and fixes the image prompt of every scene frame via apply-ops — staging (who is where and who is in front of whom), invariants of the scene’s single source background, camera and gaze, a ban on repeating the source background frame, sequence logic, layout, and movement. Frames are fixed sequentially 1→N. Changes only the image prompt. Prompt shots_fix_plan_ru.",
  "После «Отчёта»: проверяет и правит промт_картинки всех кадров сцены через apply-ops — мизансцена (кто где и кто перед кем), инварианты исходного фона, камера и взгляд, запрет повторять исходный кадр фона, логика последовательности, планировка и движение. Меняет только промт_картинки; число, порядок и план кадров не трогает. Промт shots_fix_plan_ru.":
    "After “Report”: checks and fixes the image prompt of every scene frame via apply-ops — staging (who is where and who is in front of whom), source-background invariants, camera and gaze, a ban on repeating the source background frame, sequence logic, layout, and movement. Changes only the image prompt; frame count, order, and plan stay untouched. Prompt shots_fix_plan_ru.",
  "После «Фонов»: проверяет и правит позиционирование и геометрию кадров — состав персонажей в кадре (вписывает/выписывает), где стоят и что делают, сторона экрана по ракурсу относительно точки обзора фона, непрерывность с предыдущим кадром, помещается ли персонаж при крупности (деталь/крупный). Меняет только кто/где/позы/фон/промт_картинки. Промт shots_check_plan_ru.":
    "After “Backgrounds”: checks and fixes frame positioning and geometry — character composition in frame (writes in/out), where they stand and what they do, screen side by angle relative to the background viewpoint, continuity with the previous frame, whether the character fits at this shot size (detail/close-up). Changes only who/where/poses/background/image prompt. Prompt shots_check_plan_ru.",
  "После «Фонов»: проверяет и правит позиционирование и геометрию кадров через apply-ops — состав персонажей в кадре (вписывает/выписывает), где стоят, что делают, какая сторона экрана по ракурсу относительно точки обзора фона, непрерывность с предыдущим кадром. Понимает, что деталь/крупный план может не вместить фигуру. Меняет только кто/где/позы/фон/промт_картинки. Промт shots_check_plan_ru.":
    "After “Backgrounds”: checks and fixes frame positioning and geometry via apply-ops — character composition in frame (writes in/out), where they stand, what they do, which screen side by angle relative to the background viewpoint, continuity with the previous frame. Understands that a detail/close-up may not fit a figure. Changes only who/where/poses/background/image prompt. Prompt shots_check_plan_ru.",
  "После «Целостности сценария»: превращает проблемы и дополнения в адресные задания профильным нодам (integrity-tasks.json). Данные проекта сама не меняет; профильные ноды читают свои задания, исправляют изолированные части, затем целостность перепроверяет.":
    "After “Scenario integrity”: turns issues and additions into targeted tasks for the profile nodes (integrity-tasks.json). Does not change project data itself; profile nodes read their tasks, fix isolated parts, and then integrity re-checks.",
  "После цепочки: HTML-отчёт сцен, кадров, речи и фонов. Без GPT, промта не берёт.":
    "After the chain: an HTML report of scenes, frames, speech, and backgrounds. No GPT, takes no prompt.",
  "После Шотов: финальная проверка данных, мягкое исправление/дополнение предметов, надетых вещей, переходов состояния и камеры, сборка HTML-отчёта. Без GPT, промта не берёт.":
    "After Shots: a final data check, soft fixes/additions to objects, worn items, state and camera transitions, and HTML report assembly. No GPT, takes no prompt.",
  "Постановка камеры для каждого готового шота: крупность, ракурс, точка, высота, начальный и конечный обзор, одно движение на шот. Исходные шоты и речь не меняет.":
    "Camera setup for each finished shot: shot size, angle, point, height, start and end view, one move per shot. Does not change the source shots or speech.",
  "Принимает сценарий из project.topic. Делит на сцены и биты, раскладывает на логичные кадры (единицы), назначает коды c01…/p01…/loc_*, раскладывает данные на «готово / частично / задача», пишет scene_logic.json и Frame-сцены с attrs[логика_сцены]. Промт logic_intake_v1. Вход только project.topic; general_plan не используется.":
    "Takes the script from project.topic. Splits it into scenes and beats, lays it out into logical frames (units), assigns codes c01…/p01…/loc_*, sorts data into ready / partial / task, writes scene_logic.json and Frame scenes with logic attributes. Prompt logic_intake_v1. Input is project.topic only; general_plan is not used.",
  "Проверка и совместимый экспорт съемки из текущих Шотов без вызова модели. Единственный источник — кадры[].съемка; старые отдельные постановки не используются. При отсутствии съемки требуется новый прогон Шотов.":
    "Validation and compatible export of camera work from current Shots without calling a model. The only source is the per-frame camera-work field; old standalone setups are not used. If camera work is missing, a new Shots run is required.",
  "Проверка логики: персонажи (без клонов/копий, дочерние через родителя), предметы (только реальные вещи; заявлено=описано), локации (один корень на сцену, фон_код=корень), смешивание и аниме-сериал. Код, без LLM; отчёт reports/logic-audit-report.md/.html.":
    "Logic check: characters (no clones/copies, children via parent), objects (real things only; declared=described), locations (one root per scene, background code=root), blending, and anime series. Code, no LLM; report reports/logic-audit-report.md/.html.",
  "Пространственные паспорта мест, зоны, неподвижные ориентиры и начальные состояния. Отдельный вход для Шотов.":
    "Spatial passports of places, zones, fixed landmarks, and initial states. A separate input for Shots.",
  "Публикация на 5 площадок": "Publishing to 5 platforms",
  "Сборка промптов из готовых Шотов без LLM и стиля. Выбранный вид локации и стороны света, камера, объект и положение на экране, позы и эмоции, видимое окружение из Шотов. Один промпт для одной картинки, отдельные промпты для начала и конца при точности «старт/конец». До 4900 символов на промпт.":
    "Assembling prompts from finished Shots without an LLM or style. Selected location view and cardinal sides, camera, subject and screen position, poses and emotions, visible environment from Shots. One prompt per image, separate prompts for start and end when precision is start/end. Up to 4900 characters per prompt.",
  "Смысловая проверка сценария и данных: отсутствующие участники и сущности, противники, варианты внешности, предметы, разрывы логики. Выдаёт scenario_integrity_report.json с добавлениями и планом правок для профильных нод.":
    "Semantic check of the script and data: missing participants and entities, opponents, appearance variants, objects, logic gaps. Produces scenario_integrity_report.json with additions and a fix plan for the profile nodes.",
  "Создание SFX (11Labs API / локальный синтез)": "SFX creation (11Labs API / local synthesis)",
  "Строит паспорта мест по сценам и реестру персонажей: spatial-layout-v1.json в обёртке {source_key, adapter_key, plan} + locations.json. Переиспользует проверенный handler P7 под новым ключом; нужен реестр персонажей от ноды 3.":
    "Builds place passports from scenes and the cast registry: spatial-layout-v1.json in a {source_key, adapter_key, plan} wrapper + locations.json. Reuses the proven handler P7 under a new key; needs the cast registry from node 3.",
  "Сцена + реестр → речь сцены attrs[\"речь\"]: тип нет/монолог/диалог, реплики {кто, текст, эмоция}; реплики только из персонажей сцены и реестра. Промт plan_dialogues. Проверки R-DLG-FORM, R-DLG-SPEAKER.":
    "Scene + registry → scene speech: type none/monologue/dialogue, lines {who, text, emotion}; lines only from scene characters and the registry. Prompt plan_dialogues. Checks R-DLG-FORM, R-DLG-SPEAKER.",
  "Сцена + речь + кадры + реестры + механические нарушения (vo_mode=False) → {\"qc\":{\"verdict\",\"violations\",\"fixes\",\"issues\"}}. Коды R-SEM-*, R-DLG-*, R-BG-REF; VO-правила не применяются. Промт shots_qc_plan_ru.":
    'Scene + speech + frames + registries + mechanical violations (vo_mode=False) → {"qc":{"verdict","violations","fixes","issues"}}. Codes R-SEM-*, R-DLG-*, R-BG-REF; VO rules are not applied. Prompt shots_qc_plan_ru.',
  "Сцена + речь + место/фон → apply-ops {\"frame_uuid\": \"<uuid сцены>\", \"fields\": {\"кадры\": [...]}}, 1–6 кадров; реплики раскладываются по кадрам (говорит/реплика), поля «закадр» нет. Промт scenes_to_frames_plan_ru. Код проверяет диалоги через shots_dialogue_problems.":
    'Scene + speech + place/background → apply-ops with the scene frame_uuid and a frames field, 1–6 frames; lines are distributed across frames (speaker/line), there is no voice-over field. Prompt scenes_to_frames_plan_ru. Code checks dialogues via shots_dialogue_problems.',
  "Сцена + речь + паспорт места → занятия до сцены, входы с источником, цепочка микродействий с причинами, предметы и состояние после. Промт scene_logic_ru. Поле attrs[логика_сцены]; «Шоты» читают его как обязательный вход.":
    "Scene + speech + place passport → activities before the scene, entrances with source, a chain of micro-actions with causes, objects and state after. Prompt scene_logic_ru. Stored in the scene logic attribute; “Shots” reads it as a required input.",
  "Сцена + речь + паспорт места → занятия до сцены, входы с источником, цепочка физических действий, дочерние фоны и фон_код каждого звена, предметы и состояние после. Промт логика_19.12_дочерние_фоны. Поле attrs[логика_сцены]; «Пространство» и «Шоты» читают его как обязательный вход.":
    "Scene + speech + place passport → activities before the scene, entrances with source, a chain of physical actions, child backgrounds and a background code for each link, objects and state after. Prompt 19.12 child-backgrounds logic. Stored in the scene logic attribute; “Space” and “Shots” read it as a required input.",
  "Сцена, речь, логика и паспорт локации → шоты с действием и обязательной съемкой внутри каждого кадра: независимые начало/конец, план, ракурс, точка, высота, направление, фокус, видимые, движение и стык. Число шотов определяется содержанием, без квоты. Камера не придумывается второй нодой.":
    "Scene, speech, logic, and location passport → shots with action and mandatory camera work inside each frame: independent start/end, shot size, angle, point, height, direction, focus, visible elements, movement, and join. The number of shots is determined by the content, with no quota. Camera work is not invented by a second node.",
  "Сценарий ролика": "Video script",
  "Сцены и диалоги → паспорта локаций до раскадровки: постоянная планировка, ориентиры, входы и выходы, положение объектов. Промт locations_passport_ru. Шоты используют паспорт для непрерывности пространства; нода не рисует PNG.":
    "Scenes and dialogues → location passports before storyboarding: permanent layout, landmarks, entrances and exits, object positions. Prompt locations_passport_ru. Shots use the passport for spatial continuity; the node does not draw PNGs.",
  "Сцены из шага 1 + реестр → ячейки Frame сцены: attrs источник=\"pk\", id_плана, место, персонажи, предметы, событие, сцена (50–80 слов); voiceover_text=\"\". Промт scene_skeleton_plan.":
    'Scenes from step 1 + registry → scene Frame cells: source attribute "pk", plan id, place, characters, objects, event, scene (50–80 words); voiceover_text="". Prompt scene_skeleton_plan.',
  "Тема задаёт направление всего ролика.": "The topic sets the direction of the entire video.",
  "Финальная проверка шотов после ноды 7: мягкий ремонт, проверки и отчёт (shots_audit_report.json + HTML). Код, без LLM; камера (9) не требуется. Переиспользует handler P7 под новым ключом.":
    "Final shots check after node 7: soft repair, checks, and report (shots_audit_report.json + HTML). Code, no LLM; camera (9) is not required. Reuses handler P7 under a new key.",
  "Читает scene_logic.json (нужно.предметы). Готовые факты сохраняет дословно, недостающее описание достраивает LLM с пометкой «выведено»; коды без названия/дубли пропускает. Пишет Entity(prop) pNN, project.item_descriptions и items.json.":
    "Reads scene_logic.json (required items). Keeps ready facts verbatim, completes missing descriptions with an LLM marked as “inferred”; skips codes without a name or with duplicates. Writes Entity(prop) pNN, project.item_descriptions, and items.json.",
  "Читает scene_logic.json от ноды 1 (нужно.персонажи). Готовые факты переносит дословно, недостающие характер/голос/внешность достраивает LLM и помечает как «выведено»; коллективные записи из двух имён пропускает. Пишет Entity(character) cNN, cast.json; старые коды уводит в архив.":
    "Reads scene_logic.json from node 1 (required characters). Transfers ready facts verbatim, completes missing personality/voice/appearance with an LLM and marks them as “inferred”; skips collective entries made of two names. Writes Entity(character) cNN and cast.json; moves old codes to the archive.",
  "Читает scene_logic.json от ноды 1. Готовые реплики (режим «готово») копирует дословно без LLM, очищая тире/кавычки/ремарки; для задач (режим «задача») и пустых эмоций зовёт LLM (dialogues_lf), но запрещает менять готовый текст. Пишет attrs[речь] и dialogues.json. Если речи в сцене нет — LLM не зовётся.":
    "Reads scene_logic.json from node 1. Copies ready lines (ready mode) verbatim without an LLM, cleaning dashes/quotes/stage directions; for tasks (task mode) and empty emotions calls an LLM (dialogues_lf), but forbids changing ready text. Writes speech attributes and dialogues.json. If the scene has no speech, the LLM is not called.",
  "FFmpeg финальный mp4": "FFmpeg final mp4",
  "GPT: метки звуков сопровождения по таймлайну": "GPT: soundtrack sound cues on the timeline",
  "PNG локаций по карточкам «Локации» — один лист 2x2 на локацию":
    "Location PNGs from “Locations” cards — one 2x2 sheet per location",
  "PNG локаций по карточкам «Фоны» — до генерации кадров":
    "Location PNGs from “Backgrounds” cards — before frame generation",
  "Reference-картинки повторяющихся предметов.": "Reference images of recurring objects.",
  // ── Описания групп/нод (node_groups, default_graph, описания нод проектов) ──
  "До Шотов: по каждому звену логики — где кто находится, поза, корпус, взгляд, руки, предметы; отдельно до и после.": "Before Shots: for each logic link — where each character is, pose, torso, gaze, hands, objects; separately before and after.",
  "Смысловая проверка сценария и данных: отсутствующие участники и сущности, противники, варианты внешности, предметы, разрывы логики. Выдаёт отчёт scenario_integrity_report.json с добавлениями и планом правок для профильных нод; данные не меняет.": "Semantic check of the script and data: missing participants and entities, opponents, appearance variants, objects, logic gaps. Produces scenario_integrity_report.json with additions and a fix plan for the relevant nodes; does not change data.",
  "Ремонт целостности": "Integrity repair",
  "После «Целостности сценария»: добавляет подтверждённые недостающие персонажей/варианты и участников сцен по отчёту. Коды новых записей назначаются после существующих; затем Логика/Пространство/Шоты пересобираются профильными нодами.": "After “Script integrity”: adds confirmed missing characters/variants and scene participants from the report. Codes of new records are assigned after the existing ones; then Logic/Space/Shots are rebuilt by their respective nodes.",
  "Реестр персонажей и вариации": "Character registry and variations",
  "Локации и зоны из locations_seed": "Locations and zones from locations_seed",
  "Планы/ракурсы/движение (каталог наборов)": "Shot sizes/angles/movement (set catalog)",
  "Драматургия, границы сцен, цепи действий": "Dramaturgy, scene boundaries, action chains",
  "Проверка ответа агента «персонажи» по его промту (как в nicshe)": "Check of the “characters” agent response against its prompt (as in nicshe)",
  "Проверка ответа агента «мир» по его промту (как в nicshe)": "Check of the “world” agent response against its prompt (as in nicshe)",
  "Проверка ответа агента «камера» по его промту (как в nicshe)": "Check of the “camera” agent response against its prompt (as in nicshe)",
  "Проверка ответа агента «действие» по его промту (как в nicshe)": "Check of the “action” agent response against its prompt (as in nicshe)",
  "Финальный агент-сборщик: ячейки → scene_registry + attrs кадров": "Final assembler agent: cells → scene_registry + frame attrs",
  "Проверка scene_registry и attrs кадров по промту сборщика": "Check of scene_registry and frame attrs against the assembler prompt",
  "Волна 0: карта текста → сцены с нитями/наследием → критик стыков; один агент, дальше отдаёт детализаторам": "Wave 0: text map → scenes with threads/legacy → seam critic; one agent, then hands off to detailers",
  "Паспорта персонажей (вариант chrono_dyn)": "Character passports (chrono_dyn variant)",
  "Локации из locations_seed (вариант chrono_dyn)": "Locations from locations_seed (chrono_dyn variant)",
  "Сцены+фазы — обслуживает скелет": "Scenes+phases — serves the skeleton",
  "1 фаза → 1 shot; обслуживает action": "1 phase → 1 shot; serves action",
  "Сборщик chrono_dyn: action>camera, фазы→кадры": "chrono_dyn assembler: action>camera, phases→frames",
  "Закадр целиком -> тот же текст с [ ] вокруг фрагментов-сцен (gpt-5-6-sol via kie); код проверяет склейку = закадр, при провале повтор": "Full voice-over -> the same text with [ ] around scene fragments (gpt-5-6-sol via kie); the code checks that the join equals the voice-over, retries on failure",
  "Закадр целиком -> сцены (закадр, место, персонажи, предметы, речь, сцена) + база персонажей и предметов": "Full voice-over -> scenes (voice-over, place, characters, objects, speech, scene) + character and object base",
  "Сцены + место -> кадры: план, ракурс, высота, старт/конец, обстановка кадра, промт / промт_старт / промт_конец по заготовкам родителя, конца и ребёнка": "Scenes + place -> frames: shot size, angle, height, start/end, frame setting, prompt / prompt_start / prompt_end from parent, end, and child templates",
  "Проверка кадров (смысл закадра, длина куска по шагу, точный жест vs процесс)": "Frame check (voice-over meaning, chunk length per step, exact gesture vs process)",
  "Без GPT: выбранный стиль (styles/style_*.md) дописывается после сцены к промту главного кадра (K1 VO-родителя) и в image_prompt. Лимит 4877: режется сцена по предложению, стиль — никогда.": "No GPT: the selected style (styles/style_*.md) is appended after the scene to the main-frame prompt (K1 of the VO parent) and to image_prompt. Limit 4877: the scene is cut by sentence, the style — never.",
  "После группы: HTML-отчёт сцен и кадров. Без GPT. Промты картинок — шаг img_pr, не эта группа.": "After the group: an HTML report of scenes and frames. No GPT. Image prompts are the img_pr step, not this group.",
  "Закадровый текст по кадрам": "Voice-over text per frame",
  "Разбивка на кадры": "Frame breakdown",
  "ИИ-редактор сцен 1 (режиссура)": "AI scene editor 1 (direction)",
  "Режиссура сцен, свет, ракурсы камеры и персонажи": "Scene direction, lighting, camera angles, and characters",
  "Генерация референсов предметов": "Generating object references",
  "PNG локаций до генерации кадров": "Location PNGs before frame generation",
  "ИИ-редактор сцен 2 (контроль сцен)": "AI scene editor 2 (scene control)",
  "Режиссура и контроль качества перед промтами картинок": "Direction and quality control before image prompts",
  "Генерация image-prompt'ов": "Generating image prompts",
  "Генерация animation-prompt'ов": "Generating animation prompts",

};

export default en;
