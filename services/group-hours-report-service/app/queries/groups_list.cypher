// Список учебных групп с пагинацией
MATCH (g:StudentGroup)
RETURN g
ORDER BY g.name, g.id
SKIP $offset
LIMIT $limit
