SELECT day, count(DISTINCT vessel_id) AS visitors
FROM observations
GROUP BY day
ORDER BY day;
