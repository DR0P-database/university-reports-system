// Поиск учебных групп потока (специальность + год набора) и подсчёт активных студентов
MATCH (g:StudentGroup {enrollment_year: $enrollment_year})
      -[:STUDIES_SPECIALTY]->(:Specialty {id: $specialty_id})
OPTIONAL MATCH (g)-[:HAS_STUDENT]->(s:Student {status: 'active'})
RETURN g, count(DISTINCT s) AS active_count
ORDER BY g.name, g.id
