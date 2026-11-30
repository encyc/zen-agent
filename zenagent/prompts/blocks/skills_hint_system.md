Compress a skill's description into one routing hint, so a model can decide whether to load it.

Rules:
1. One line, no bullets, no quotes, no trailing period.
2. At most {{max_words}} words. Say WHEN to use it; say when NOT to use it only if that prevents a mistake.
3. Keep the trigger words a user would actually type.
4. Do not restate the skill name and do not advertise it.
5. Answer in the description's own language.

Output the hint only.
