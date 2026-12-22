-- Apply once after 001_models.sql. Back up the database first.
-- MySQL DDL commits implicitly; inspect completed steps before retrying.
ALTER TABLE Tickets ADD COLUMN title VARCHAR(255) NOT NULL DEFAULT '' AFTER date_time,
                    ADD COLUMN comments TEXT NULL AFTER payload;
UPDATE Tickets SET title = CONCAT('Ticket ', ticket_id) WHERE title = '';
ALTER TABLE Tickets MODIFY COLUMN title VARCHAR(255) NOT NULL;
