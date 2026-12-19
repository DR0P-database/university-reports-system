// Поиск всех неотменённых занятий в выбранном календарном году
MATCH (:StudentGroup)-[:HAS_SCHEDULE]->(sc:Schedule)
WHERE sc.scheduled_date >= $date_from
  AND sc.scheduled_date <= $date_to
  AND sc.status <> 'cancelled'
RETURN sc
ORDER BY sc.scheduled_date, sc.start_time, sc.id
