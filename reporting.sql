-- Counts and rates for each model and Windows image version with reports.
SELECT
    r.laptop_model,
    r.image_version,
    COUNT(*) AS total,
    SUM(r.status = 'PASS') AS passed,
    SUM(r.status = 'FAIL') AS failed,
    ROUND(100.0 * SUM(r.status = 'PASS') / COUNT(*), 2) AS pass_percent,
    ROUND(100.0 * SUM(r.status = 'FAIL') / COUNT(*), 2) AS fail_percent
FROM Reports AS r
GROUP BY r.laptop_model, r.image_version
ORDER BY r.laptop_model, r.image_version;

-- Counts and rates across all image versions for each model.
SELECT
    r.laptop_model,
    COUNT(*) AS total,
    SUM(r.status = 'PASS') AS passed,
    SUM(r.status = 'FAIL') AS failed,
    ROUND(100.0 * SUM(r.status = 'PASS') / COUNT(*), 2) AS pass_percent,
    ROUND(100.0 * SUM(r.status = 'FAIL') / COUNT(*), 2) AS fail_percent
FROM Reports AS r
GROUP BY r.laptop_model
ORDER BY r.laptop_model;

-- Counts and rates across all models for each image version.
SELECT
    r.image_version,
    COUNT(*) AS total,
    SUM(r.status = 'PASS') AS passed,
    SUM(r.status = 'FAIL') AS failed,
    ROUND(100.0 * SUM(r.status = 'PASS') / COUNT(*), 2) AS pass_percent,
    ROUND(100.0 * SUM(r.status = 'FAIL') / COUNT(*), 2) AS fail_percent
FROM Reports AS r
GROUP BY r.image_version
ORDER BY r.image_version;
