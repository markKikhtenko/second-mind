---
name: Relationship Extraction
description: Извлечение только явно следующих из текста типизированных связей между сущностями
version: 1.0.0
---

# Связи сущностей

1. Используй `link_entities` только для связи, прямо следующей из сообщения.
2. Разрешённые типы: owns, uses, part_of, connected_to, located_in, related_to, depends_on, belongs_to_project, replaces, interacts_with.
3. Передавай `source_memory_id`, если связь подтверждена сохранённой записью.
4. Не преобразуй близость упоминаний в причинную или владельческую связь.

Пример: «NanoPi подключён к роутеру, на нём работает OpenClash» → NanoPi connected_to роутер; NanoPi uses OpenClash. Связь роутера с OpenClash из этой фразы не следует.
