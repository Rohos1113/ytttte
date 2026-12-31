/**
 * EN-словарь: дополнительные секции оркестратора, HITL и action-layer (orch-extra).
 * Ключ — точный русский текст из UI; перевод — английский.
 */

const en: Record<string, string> = {
  // managed-launch-section
  "Ожидать штатное восстановление": "Wait for standard recovery",
  "Обращаться к человеку": "Escalate to a human",
  "Один повтор после исчерпания штатных попыток": "One retry after standard attempts are exhausted",
  "Выбирать разрешённый профиль восстановления": "Choose an allowed recovery profile",
  "Исходный контракт": "Original contract",
  "Исправить только формат JSON": "Fix JSON format only",
  "Обязательные операции записи": "Required write operations",
  "Предыдущая отправка не подтверждена. Проверьте сохранённый запуск; новая отправка заблокирована.":
    "The previous submission is not confirmed. Check the saved launch; a new submission is blocked.",
  "Локальная история отправок недоступна. Запуск запрещён до восстановления сохранения.":
    "The local submission history is unavailable. Launching is forbidden until saving is restored.",
  "Не удалось прочитать текущий граф и разрешения. Запуск закрыт.":
    "Failed to read the current graph and permissions. Launching is closed.",
  "Показано сохранённое состояние запуска.": "The saved launch state is shown.",
  "Сохранённый запуск ещё не найден. Повторная отправка автоматически не выполняется.":
    "The saved launch has not been found yet. A repeated submission is not performed automatically.",
  "Состояние прочитано.": "State read.",
  "Состояние запуска не подтверждено. Новая отправка запрещена.":
    "The launch state is not confirmed. A new submission is forbidden.",
  "Не удалось сохранить идентификатор отправки. Запуск не отправлен.":
    "Failed to save the submission ID. The launch was not sent.",
  "Сохраняются разрешения и передаётся первая нода runtime…":
    "Saving permissions and handing over the first runtime node…",
  "Запуск принят. Следующие переходы выполняет конвейер.":
    "Launch accepted. The pipeline performs the following transitions.",
  "Запуск удержан; требуется проверить причину.": "Launch held; the reason needs to be checked.",
  "Ответ запуска не подтверждён. Проверьте сохранённое состояние; повторный запуск заблокирован.":
    "The launch response is not confirmed. Check the saved state; a repeated launch is blocked.",
  "Пользователь разрешил выбранную область, стратегии и общий лимит через единый запуск.":
    "The user authorized the selected scope, strategies and overall limit through a single launch.",
  "Автономный запуск выбранной области": "Autonomous launch of the selected scope",
  "Выберите ноды, разрешённые стратегии и общий лимит. Система запускает цепочку и проверяет разрешения перед дальнейшими действиями.":
    "Select nodes, allowed strategies and an overall limit. The system starts the chain and checks permissions before further actions.",
  "Область текущего графа": "Current graph scope",
  "Заранее разрешённые профили": "Pre-approved profiles",
  "Разрешить профиль {id}": "Allow profile {id}",
  "до {n} выходных токенов": "up to {n} output tokens",
  "Система выбирает только из отмеченного списка. Повтор с другим профилем использует ту же единственную recovery-попытку.":
    "The system chooses only from the checked list. A retry with another profile uses the same single recovery attempt.",
  "Общий лимит запросов": "Overall request limit",
  "Лимит единого запуска": "Single launch limit",
  "В лимит входят цикл решений, исполнитель и медиа-операции. Цена неизвестна; лимит запросов не гарантирует денежный потолок.":
    "The limit covers the decision loop, executors and media operations. The price is unknown; the request limit does not guarantee a money cap.",
  "Запустить выбранную область": "Launch the selected scope",
  "Разрешённая область: {nodes}": "Allowed scope: {nodes}",
  "Разрешённые профили: {profiles}": "Allowed profiles: {profiles}",
  "Запуск: {status} · выполнено {progress}": "Launch: {status} · completed {progress}",
  "передан конвейеру": "handed to the pipeline",
  "удержан · нужен человек": "held · a human is needed",
  "не подтверждено": "not confirmed",
  "Сейчас: {nodes}": "Now: {nodes}",
  "нет подтверждённой активной ноды": "no confirmed active node",
  "Управление завершено": "Control finished",
  "Управление удержано": "Control held",
  "Управление включено": "Control enabled",
  "запросы {used}/{limit}": "requests {used}/{limit}",
  "Ожидание: {reason}": "Waiting: {reason}",
  "Подготовка или передача запуска не завершилась. Обычное возобновление запрещено; подробности сохранены в истории.":
    "Launch preparation or handoff did not complete. A normal resume is forbidden; details are saved in the history.",
  "Выбранная область выполнена. Это не означает завершение всего проекта или проверку художественного качества.":
    "The selected scope is complete. This does not mean the whole project is finished or that artistic quality has been checked.",
  "Проверить сохранённое состояние": "Check the saved state",

  // telemetry-section
  "1 ч": "1 h",
  "24 ч": "24 h",
  "7 дней": "7 days",
  "всё время": "all time",
  "Оценка по тарифам, откалиброванным по списанию кредитов Kie (кэш учтён); возможны отклонения для других форм запросов.":
    "Estimate based on tariffs calibrated against Kie credit charges (cache included); deviations are possible for other request types.",
  "Vibecode: {cost} ({calls} запрос(ов)) — оценка по прайсу из снимка каталога (файл-снимок каталога, дата снимка неизвестна), не откалибрована по списанию. Фактический баланс в Vibecode может отличаться.":
    "Vibecode: {cost} ({calls} request(s)) — an estimate from the catalog snapshot price list (catalog snapshot file, snapshot date unknown), not calibrated against charges. The actual balance in Vibecode may differ.",
  "У {n} запрос(ов) стоимость неизвестна: провайдер не вернул usage или модели нет в прайсе (в сумму они входят как $0).":
    "For {n} request(s) the cost is unknown: the provider did not return usage or the model is not in the price list (they are included in the total as $0).",
  "неизвестно": "unknown",
  "Телеметрия · проект #{id}": "Telemetry · project #{id}",
  "обновление…": "updating…",
  "Сводка по уже записанному журналу (наблюдение, диагностика, цикл решений, действия) за весь проект, а не по одному наблюдению. Ничего не изменяет и не запускает.":
    "Summary of the already recorded journal (observation, diagnostics, decision loop, actions) for the whole project, not for a single observation. It changes and launches nothing.",
  "Телеметрия недоступна; сохранённые значения могут быть устаревшими.":
    "Telemetry is unavailable; saved values may be outdated.",
  "Инциденты": "Incidents",
  "Всего: {total} · требуют внимания: {blocking} · подтверждённо исправлено: {resolved}":
    "Total: {total} · need attention: {blocking} · confirmed fixed: {resolved}",
  "Цикл решений": "Decision loop",
  "Завершённых циклов: {terminal} / {total} · доля случаев, переданных человеку: {rate}":
    "Completed loops: {terminal} / {total} · share of cases handed to a human: {rate}",
  "Среднее число шагов модели: {avg} из максимум {max} (предохранитель от зацикливания)":
    "Average model steps: {avg} out of a maximum of {max} (loop guard)",
  "Задержка запросов к модели": "Model request latency",
  "Завершённых запросов к модели (начало и конец) не записано.":
    "No completed model requests (start and end) have been recorded.",
  "{node}: {count} запрос(ов), ~{avg} с ({min}–{max} с)": "{node}: {count} request(s), ~{avg} s ({min}–{max} s)",
  "Без завершения: {n} запрос(ов) — не скрыто, это операционно значимо.":
    "Without completion: {n} request(s) — not hidden, this is operationally significant.",
  "Лимит запросов по запускам": "Request limit per run",
  "Управляемые запуски для этого проекта ещё не включались.":
    "Managed launches have not been enabled for this project yet.",
  "на паузе": "paused",
  "Лимит запросов учитывает цикл решений, исполнителей и медиа; это не денежный потолок.":
    "The request limit covers the decision loop, executors and media; it is not a money cap.",
  "Стоимость запросов к языковым моделям": "Language model request cost",
  "Пока не отслежено ни одного реального вызова (нет ключей доступа или ни один запрос ещё не ушёл).":
    "No real call has been tracked yet (there are no access keys or no request has been sent yet).",
  "{cost} за {calls} запрос(ов)": "{cost} for {calls} request(s)",
  "({n} с ошибкой)": "({n} with error)",
  "Токены: {input} на входе / {output} на выходе": "Tokens: {input} input / {output} output",
  "{n} из кэша": "{n} from cache",
  "{model}: {cost} ({calls} запрос(ов))": "{model}: {cost} ({calls} request(s))",
  "Цена записана счётчиком расходов по тарифу на момент вызова; это не ценовое предложение провайдера.":
    "The price is recorded by the spend counter at the tariff in effect at the time of the call; this is not a provider quote.",

  // spend-section
  "время неизвестно": "time unknown",
  "идёт": "running",
  "закрыт": "closed",
  "{when} · {run} · {group} · {state} · {cost}": "{when} · {run} · {group} · {state} · {cost}",
  "без лимита": "no limit",
  "отправлена": "submitted",
  "в ожидании": "waiting",
  "в очереди": "queued",
  "генерируется": "generating",
  "готова": "done",
  "ошибка": "error",
  "исход неизвестен": "outcome unknown",
  "отменена": "cancelled",
  "статус неизвестен": "status unknown",
  "провайдер неизвестен": "provider unknown",
  "модель неизвестна": "model unknown",
  "{label}: {spent} из {limit}": "{label}: {spent} of {limit}",
  "лимит превышен на {amount}": "over the limit by {amount}",
  "осталось {amount}": "left {amount}",
  "Расход: {label}": "Spend: {label}",
  "Расходы надзорного слоя (локальный учёт)": "Supervision layer costs (local accounting)",
  "Данные о расходах недоступны.": "Spend data unavailable.",
  "Сегодня (все проекты)": "Today (all projects)",
  "Проект": "Project",
  "Запуск {id}": "Run {id}",
  "Запуск": "Run",
  "Запуск для расчёта расхода": "Run for spend calculation",
  "не выбран": "not selected",
  "Нет активного управляемого запуска: расход запуска не считается.":
    "No active managed run: the run's spend is not counted.",
  "Выберите прошлый запуск, чтобы увидеть его расход.": "Select a past run to see its spend.",
  "Лимит 0 означает «без лимита». Превышение лимита блокирует новые платные запросы до отправки.":
    "A limit of 0 means “no limit”. Exceeding the limit blocks new paid requests before they are sent.",
  "Задачи провайдера медиа · {n}": "Provider media tasks · {n}",
  "Задач пока нет.": "No tasks yet.",
  "событий: {n}": "events: {n}",
  "оценка {n} кр.": "estimate {n} cr.",
  "обновлено {when}": "updated {when}",

  // autonomy-section
  "Автоисправление после сбоя": "Auto-fix after a failure",
  "Разобрав сбой, оркестратор сам начинает чинить. Выключено — пишет разбор и присылает карточку с предложением.":
    "After analyzing a failure, the orchestrator starts fixing it itself. When off, it writes the analysis and sends a card with a suggestion.",
  "Автоповтор после сбоя": "Auto-retry after a failure",
  "Сам перезапускает упавшую ноду. Это новый платный вызов модели. Работает вместе с автоисправлением.":
    "Restarts the failed node itself. This is a new paid model call. Works together with auto-fix.",
  "Автосмена модели на не дороже": "Auto-switch to a model no more expensive",
  "Сам ставит на ноду другую модель, только если она не дороже текущей. Дороже или цена неизвестна — карточка.":
    "Sets another model on the node itself, only if it is not more expensive than the current one. More expensive or unknown price — a card.",
  "Вход в студию закончился. Обновите страницу и войдите снова.":
    "Your studio session has expired. Refresh the page and log in again.",
  "Менять автономию может только человек из интерфейса студии.":
    "Only a human can change autonomy from the studio interface.",
  "Сервер не принял значения: проверьте пределы чисел.":
    "The server did not accept the values: check the numeric limits.",
  "Не удалось сохранить. Проверьте связь и попробуйте ещё раз.":
    "Failed to save. Check the connection and try again.",
  "Настройки автономии не загрузились. Обновите страницу или попробуйте позже.":
    "Autonomy settings failed to load. Refresh the page or try again later.",
  "Сохранено. Новые правила действуют со следующего сбоя.":
    "Saved. The new rules apply from the next failure.",
  "Загружаю настройки автономии…": "Loading autonomy settings…",
  "Что оркестратор делает сам, когда нода падает. Разбор сбоя пишется в чат всегда. Правка промтов и удаление — всегда через карточку подтверждения.":
    "What the orchestrator does on its own when a node fails. The failure analysis is always written to the chat. Prompt edits and deletions always go through a confirmation card.",
  "автономно": "autonomous",
  "с подтверждением": "with confirmation",
  "Пока выключено автоисправление, этот переключатель ничего не делает сам.":
    "While auto-fix is off, this switch does nothing on its own.",
  "Автоповторов подряд на одну ноду": "Consecutive auto-retries per node",
  "от {from} до {to}": "from {from} to {to}",
  "Потолок одного автозапуска, $": "Single auto-start cap, $",
  "Оценка автозапуска выше потолка или неизвестна — вместо запуска придёт карточка.":
    "The auto-start estimate is above the cap or unknown — a card will arrive instead of a run.",
  "Число автоповторов — целое от {from} до {to}.":
    "The number of auto-retries must be an integer from {from} to {to}.",
  "Потолок — от {from} до {to} $.": "The cap must be from {from} to {to} $.",
  "Сохраняю…": "Saving…",
  "Сохранить": "Save",
  "Отменить правки": "Discard changes",
  "Последнее изменение: {when}.": "Last change: {when}.",

  // kill-switch-section
  "Состояние аварийного стопа недоступно.": "Emergency stop state is unavailable.",
  "Сервер отклонил изменение: нужно основание не короче 3 символов.":
    "The server rejected the change: a rationale of at least 3 characters is required.",
  "Аварийный стоп оркестратора": "Orchestrator emergency stop",
  "ВКЛЮЧЁН": "ON",
  "выключен": "disabled",
  "состояние неизвестно": "state unknown",
  "Включённый стоп запрещает любой новый запрос супервизора, шаг модели решений, восстановление и новый тик управляемого проекта до отправки и списания. Уже отправленный запрос не отменяется. Чтение, журнал и диагностика работают. Обычные (неуправляемые) проекты не затрагиваются. Выключение возобновляет работу без других действий.":
    "An enabled stop blocks any new supervisor request, decision-model step, recovery and new managed project tick before sending and charging. An already sent request is not cancelled. Reading, the journal and diagnostics keep working. Regular (unmanaged) projects are not affected. Disabling it resumes work without other actions.",
  "Новые запросы супервизора заблокированы. Включил: {actor}":
    "New supervisor requests are blocked. Enabled by: {actor}",
  "(сторож)": "(watchdog)",
  "основание: {rationale}": "reason: {rationale}",
  "Основание оператора": "Operator rationale",
  "Основание аварийного стопа": "Emergency stop rationale",
  "не короче 3 символов": "at least 3 characters",
  "Снять аварийный стоп": "Clear emergency stop",
  "Подтвердить: остановить всё": "Confirm: stop everything",
  "Отмена": "Cancel",
  "Включить аварийный стоп": "Enable emergency stop",
  "Сторож: {watchdog} · запрос без ответа > {timeout} с · тишина в журнале > {idle} с · только помечает, ничего не повторяет · автоматический стоп при зависании: {kill}.":
    "Watchdog: {watchdog} · unanswered request > {timeout} s · log silence > {idle} s · only marks, repeats nothing · automatic stop on stall: {kill}.",
  "включён": "enabled",
  "Последнее изменение: {state} · {actor} · {rationale}":
    "Last change: {state} · {actor} · {rationale}",
  "снят": "cleared",

  // reserves-section
  "Список резервов недоступен.": "The list of holds is unavailable.",
  "Сервер отклонил снятие резерва. Обновите список и повторите.":
    "The server rejected the hold release. Refresh the list and try again.",
  "{usd} ({credits} кр.)": "{usd} ({credits} cr.)",
  "{credits} кр.": "{credits} cr.",
  "Снять резерв {money} по шагу «{step}»? Вы сверили кабинет провайдера?":
    "Release the hold of {money} for step “{step}”? Have you checked the provider dashboard?",
  "Резерв снят: {n} кр.": "Hold released: {n} cr.",
  "Удерживаемые резервы слоя действий · {n} кр.": "Pending action-layer holds · {n} cr.",
  "Работа этих шагов шла в воркере, итог в учёт не попал, поэтому сумма удерживается в потолке. Проверьте списания в кабинете провайдера и только потом снимайте резерв (деньги это не возвращает).":
    "The work of these steps ran in the worker and the outcome was not recorded, so the amount is held against the cap. Check the charges in the provider dashboard and only then release the hold (this does not return the money).",
  "{title} · шаг {index} · {money} · {status}": "{title} · step {index} · {money} · {status}",
  "Причина снятия резерва: {key}": "Reason for releasing the hold: {key}",
  "что проверили в кабинете (не короче 3 символов)":
    "what you checked in the provider dashboard (at least 3 characters)",
  "Снять резерв": "Release hold",

  // publications-section
  "Список публикаций недоступен.": "The list of publications is unavailable.",
  "Выберите проект, чтобы увидеть публикации.": "Select a project to see publications.",
  "Публикации": "Published",
  "{done} из {total}": "{done} of {total}",
  "Автопубликация выключена в настройках сервера: шаг «Публикация» ничего не выложит.":
    "Auto-publishing is disabled in the server settings: the “Publishing” step will not post anything.",
  "Финального видео пока нет.": "No final video yet.",
  "Готовый ролик": "Finished video",
  "подпись: {caption}": "caption: {caption}",
  "пусто": "empty",
  "опубликовано": "published",
  "не опубликовано": "not published",
  "Опубликовать можно из чата «ИИ-агент»: попросите «опубликуй ролик», агент покажет карточку со всеми площадками без публикации, и ролик уйдёт только после вашего подтверждения.":
    "You can publish from the “AI agent” chat: ask “publish the video”; the agent will show a card with all platforms without publishing, and the video will go out only after your confirmation.",

  // node-coverage-section
  "Покрытие нод": "Node coverage",
  "Загрузка…": "Loading…",
  "Покрытие нод недоступно: сервер не ответил.":
    "Node coverage unavailable: the server did not respond.",
  "Что оркестратор делает с каждым типом ноды: запускает и проверяет, только наблюдает или оставляет человеку. Данные берутся из реестра возможностей, ничего не запускает и не изменяет.":
    "What the orchestrator does with each node type: runs and checks it, only observes it, or leaves it to a human. The data comes from the capability registry; it launches and changes nothing.",
  "В реестре нет ни одной ноды.": "There is no node in the registry.",
  "Нет описания возможностей: {nodes}.": "No capability description: {nodes}.",
  "Нода": "Node",
  "Уровень": "Level",
  "Что проверяется": "What is verified",
  "Автовосстановление": "Auto-recovery",
  "Смысловое качество результата не проверяется: проверки касаются формата, наличия данных и целостности.":
    "The semantic quality of the result is not verified: checks cover format, data presence and integrity.",

  // registrar-sections / observation-section
  "Автономия": "Autonomy",
  "Наблюдение, автономный запуск и телеметрия": "Observation, autonomous launch and telemetry",
  "Аварийный стоп": "Emergency stop",
  "Траты": "Spend",
  "Резервы бюджета": "Budget holds",
  "Журнал": "Journal",
  "Выберите проект в студии для наблюдения.": "Select a project in the studio to observe.",

  // hitl-banner / visual-hitl-gallery
  "Сценарий": "Script",
  "Закадровый текст": "Voice-over text",
  "Референс героя": "Hero reference",
  "Картинки кадров": "Frame images",
  "Клипы кадров": "Frame clips",
  "Финальный ролик": "Final video",
  "Согласуй сценарий ролика, прежде чем мы пойдём писать закадровый текст.":
    "Approve the video script before we write the voice-over.",
  "Закадровый текст, разбитый по кадрам. После approve пойдёт раскадровка.":
    "Voice-over text split by frames. After approval, storyboarding begins.",
  "Reference-картинка героя. После approve пойдёт генерация всех сцен.":
    "Hero reference image. After approval, all scenes are generated.",
  "Все картинки кадров. Можно одобрить целиком или отклонить.":
    "All frame images. You can approve them all or reject them.",
  "Все клипы кадров. После approve пойдёт сборка с озвучкой.":
    "All frame clips. After approval, assembly with voice-over begins.",
  "Финальный mp4. После approve пайплайн опубликует на 5 площадок.":
    "Final mp4. After approval, the pipeline will publish to 5 platforms.",
  "Требуется решение пользователя.": "A user decision is required.",
  "Открыть проверку": "Open review",
  "Одобрение: {title}": "Approval: {title}",
  "Одобрено": "Approved",
  "Отправлено на перегенерацию": "Sent for regeneration",
  "Отклонено": "Rejected",
  "Отправлено на правку": "Sent for revision",
  "Решение записано": "Decision recorded",
  "Ошибка: {text}": "Error: {text}",
  "Что поменять?": "What to change?",
  "Например: «Сделай героя моложе, тон более динамичный, добавь упоминание про космос»":
    "For example: “Make the hero younger, the tone more dynamic, add a mention of space”",
  "Изменить промт": "Edit prompt",
  "Отклонить": "Reject",
  "Перегенерировать": "Regenerate",
  "Одобрить": "Approve",
  "Применить правки": "Apply changes",
  "Превью картинки": "Image preview",
  "Превью видео": "Video preview",
  "Содержимое ({n} симв.)": "Contents ({n} chars)",
  "Превью недоступно — открой папку проекта или дождись артефакта.":
    "Preview unavailable — open the project folder or wait for the artifact.",
  "{label}: {count} кадр(ов)": "{label}: {count} frame(s)",
  "Нет ожидающих решений": "No pending decisions",
  "Отклонить все": "Reject all",
  "Перегенерировать все": "Regenerate all",
  "Одобрить все": "Approve all",

  // run-progress
  "Загружаю состояние плана…": "Loading plan state…",
  "Выполнение плана": "Plan execution",
  "Выполнение: {status}": "Execution: {status}",
  "прервано перезапуском": "interrupted by restart",
  "Продолжить": "Continue",
  "Останавливаю…": "Stopping…",
  "Остановить": "Stop",
  "Прогресс шага {n}": "Step {n} progress",
  "Стоимость: оценка {credits}": "Cost: estimate {credits}",
  "фактически {credits}": "actual {credits}",
  "факт пока неизвестен": "actuals not known yet",
  "Остановлено: {text}": "Stopped: {text}",
  "Состояние шага неизвестно: проверьте результат вручную, автоповтора нет.":
    "Step state is unknown: check the result manually; there is no auto-retry.",
  "Потрачено по журналу": "Spent per journal",
  "Зарезервировано (макс.)": "Reserved (max.)",
  "из потолка {cap} кр.": "out of a cap of {cap} cr.",
  "Потрачено (факт): {credits}": "Spent (actual): {credits}",
  "План прерван перезапуском. «Продолжить» не повторяет шаг с неизвестным исходом.":
    "The plan was interrupted by a restart. “Continue” does not repeat a step with an unknown outcome.",
  "Окно возобновления истекло: сервер потребует новое подтверждение.":
    "The resume window has expired: the server will require a new confirmation.",
  "Причина остановки: {reason}": "Stop reason: {reason}",
  "Ошибка плана: {text}": "Plan error: {text}",

  // star-rating
  "Оценка: {v} из 5": "Rating: {v} out of 5",
  "Наведи и кликни, чтобы оценить": "Hover and click to rate",
  "{value} из 5": "{value} out of 5",
  "{n} из 5": "{n} out of 5",
};

export default en;
