-- Apply once after 002_ticket_details.sql. Back up the database first.
-- MySQL DDL commits implicitly; inspect completed steps before retrying.
ALTER TABLE Tickets ADD COLUMN all_models TINYINT NOT NULL DEFAULT 0,
    ADD CONSTRAINT chk_tickets_all_models CHECK (all_models IN (0, 1));

CREATE TABLE TicketModels (
    ticket_id BIGINT NOT NULL,
    model_id BIGINT NOT NULL,
    PRIMARY KEY (ticket_id, model_id),
    CONSTRAINT fk_ticketmodels_ticket FOREIGN KEY (ticket_id)
        REFERENCES Tickets(ticket_id) ON DELETE CASCADE,
    CONSTRAINT fk_ticketmodels_model FOREIGN KEY (model_id)
        REFERENCES Models(model_id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;

INSERT INTO TicketModels (ticket_id, model_id)
SELECT t.ticket_id, m.model_id FROM Tickets t JOIN Models m ON t.laptop_model = m.name;

ALTER TABLE Reports ADD COLUMN laptop_model VARCHAR(255) NULL AFTER image_version;
UPDATE Reports r JOIN Tickets t ON t.ticket_id = r.ticket_id SET r.laptop_model = t.laptop_model;
ALTER TABLE Reports MODIFY COLUMN laptop_model VARCHAR(255) NOT NULL,
    ADD CONSTRAINT fk_reports_model FOREIGN KEY (laptop_model)
    REFERENCES Models(name) ON UPDATE CASCADE ON DELETE RESTRICT;

ALTER TABLE Tickets DROP FOREIGN KEY fk_tickets_model;
ALTER TABLE Tickets DROP COLUMN laptop_model;
