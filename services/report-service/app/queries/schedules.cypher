// Поиск завершённых занятий, групп и их студентов по найденным лекциям за период
MATCH (g:StudentGroup)-[:HAS_SCHEDULE]->(sc:Schedule)
WHERE sc.lecture_id IN $lecture_ids
  AND sc.scheduled_date >= $date_from
  AND sc.scheduled_date <= $date_to
  AND sc.status = 'completed'
  AND ($department_id IS NULL OR g.department_id = $department_id)
  AND ($specialty_id IS NULL OR g.specialty_id = $specialty_id)
OPTIONAL MATCH (g)-[:HAS_STUDENT]->(s:Student)
RETURN sc, g, collect(DISTINCT s.id) AS student_ids
ORDER BY sc.scheduled_date, sc.start_time, sc.id
