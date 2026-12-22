-- Apply once after 003_multiple_models.sql. Back up the database first.
-- MySQL DDL commits implicitly; inspect completed steps before retrying.
CREATE TABLE Tests (
    test_id BIGINT NOT NULL AUTO_INCREMENT,
    name VARCHAR(255) NOT NULL,
    image_version VARCHAR(255) NOT NULL,
    enabled TINYINT NOT NULL DEFAULT 0,
    generation BIGINT NOT NULL DEFAULT 1,
    PRIMARY KEY (test_id),
    CONSTRAINT chk_tests_enabled CHECK (enabled IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;

CREATE TABLE TestTickets (
    test_id BIGINT NOT NULL,
    ticket_id BIGINT NOT NULL,
    PRIMARY KEY (test_id, ticket_id),
    CONSTRAINT fk_testtickets_test FOREIGN KEY (test_id)
        REFERENCES Tests(test_id) ON DELETE CASCADE,
    CONSTRAINT fk_testtickets_ticket FOREIGN KEY (ticket_id)
        REFERENCES Tickets(ticket_id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;
