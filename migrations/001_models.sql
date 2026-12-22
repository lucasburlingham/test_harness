-- Apply once to the original schema. Back up the database first.
-- MySQL DDL commits implicitly; do not rerun without checking each completed step.
CREATE TABLE Models (
    model_id BIGINT NOT NULL AUTO_INCREMENT,
    name VARCHAR(255) NOT NULL,
    PRIMARY KEY (model_id),
    UNIQUE KEY uq_models_name (name)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;

INSERT INTO Models (name)
SELECT DISTINCT laptop_model FROM Tickets;

ALTER TABLE Tickets
    ADD CONSTRAINT fk_tickets_model FOREIGN KEY (laptop_model)
    REFERENCES Models(name) ON UPDATE CASCADE ON DELETE RESTRICT;
