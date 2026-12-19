// Один большой Cypher-запрос для ЛР3: группа, её студенты и всё расписание
MATCH (g:StudentGroup {id: $group_id})
OPTIONAL MATCH (g)-[:HAS_STUDENT]->(s:Student)
OPTIONAL MATCH (g)-[:HAS_SCHEDULE]->(sc:Schedule)
RETURN g,
       collect(DISTINCT s) AS students,
       collect(DISTINCT sc) AS schedules
