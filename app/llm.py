from anthropic import AsyncAnthropic

SYSTEM = (
    "Ты — редактор-аналитик Telegram-канала. Пишешь по-русски, коротко и по делу, "
    "без воды и комплиментов. Только обычный текст: никакого markdown "
    "(без **, __, #, `), структуру делай эмодзи-маркерами и пустыми строками. "
    "Не выдумывай факты и цифры: опирайся только на присланные посты."
)

SUMMARY_FORMAT = (
    "Формат сводки:\n"
    "🧭 О ЧЁМ ПИСАЛИ — 3–6 главных тем, по строке на тему, с датами\n"
    "🔥 ЧТО ЗАШЛО — самые сильные посты и почему (просмотры/реакции)\n"
    "🧊 ЧТО ПРОСЕЛО — если есть\n"
    "📌 ВЫВОД — 1–2 предложения\n"
    "Не длиннее 1800 символов."
)


WRITER = (
    "Ты пишешь посты за автора Telegram-канала. Образцы показывают его голос: "
    "повтори длину, ритм, обращение к читателю, эмодзи и манеру заголовков. "
    "Темы, факты и фразы из образцов не копируй. "
    "Первая строка — короткий конкретный крючок. Абзацы по 1–3 строки. "
    "В конце один понятный призыв к действию. "
    "Без штампов: «в современном мире», «давайте разберёмся», «не секрет, что», "
    "«подводя итог». Без хайпа и обещаний дохода. "
    "Факты, цифры и ссылки бери только из задания автора, не выдумывай. "
    "Только обычный текст без markdown. Верни только готовый пост."
)


class LLM:
    def __init__(self, api_key: str, model: str):
        self.client = AsyncAnthropic(api_key=api_key)
        self.model = model

    async def _ask(self, prompt: str, max_tokens: int = 2000, system: str = SYSTEM) -> str:
        r = await self.client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        return "".join(b.text for b in r.content if b.type == "text").strip()

    async def summarize(self, chunks: list[str], label: str, channel: str) -> str:
        head = f"Канал: {channel}\nПериод: {label}\n\n"
        if len(chunks) == 1:
            return await self._ask(
                head + SUMMARY_FORMAT + "\n\nПосты:\n\n" + chunks[0]
            )
        partials = []
        for i, ch in enumerate(chunks, 1):
            partials.append(
                await self._ask(
                    head
                    + f"Это часть {i} из {len(chunks)} постов периода. Сделай конспект: "
                    "темы, самые заметные посты (с датами и цифрами). До 1200 символов.\n\n"
                    + ch,
                    max_tokens=1200,
                )
            )
        merged = "\n\n---\n\n".join(partials)
        return await self._ask(
            head
            + "Ниже конспекты частей одного периода. Объедини в итоговую сводку.\n"
            + SUMMARY_FORMAT
            + "\n\nКонспекты:\n\n"
            + merged
        )

    async def post(self, channel: str, topic: str, samples: str) -> str:
        return await self._ask(
            f"Канал: {channel}\n\n=== ОБРАЗЦЫ ГОЛОСА ===\n{samples}\n\n"
            f"=== ЗАДАНИЕ АВТОРА ===\n{topic}",
            max_tokens=3000,
            system=WRITER,
        )

    async def ideas(
        self, channel: str, today: str, recent: str, top: str, focus: str | None
    ) -> str:
        prompt = (
            f"Канал: {channel}\nСегодня: {today}\n\n"
            "Предложи 5 идей постов на ЗАВТРА. Для каждой:\n"
            "• формат (текст / опрос / подборка / мем / разбор и т.п.)\n"
            "• первая строка поста (крючок)\n"
            "• суть в 1–2 строки\n"
            "• почему должно зайти — со ссылкой на конкретные прошлые посты из данных\n"
            "В конце блок ⚠️ НЕ ПОВТОРЯТЬ: темы, которые уже были в последние 7 дней.\n"
            "Держи голос и тематику канала. Не длиннее 2200 символов.\n"
        )
        if focus:
            prompt += f"\nПожелание автора: {focus}\n"
        prompt += (
            "\n=== ПОСЛЕДНИЕ ПОСТЫ (свежие) ===\n" + recent +
            "\n\n=== ЛУЧШИЕ ПОСТЫ ЗА ТРИ МЕСЯЦА (по просмотрам) ===\n" + top
        )
        return await self._ask(prompt, max_tokens=2500)
