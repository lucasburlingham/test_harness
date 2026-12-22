-- MySQL 8.0.16 or later. Run against an existing, empty database.
CREATE TABLE Models (
    model_id BIGINT NOT NULL AUTO_INCREMENT,
    name VARCHAR(255) NOT NULL,
    PRIMARY KEY (model_id),
    UNIQUE KEY uq_models_name (name)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;

CREATE TABLE Tickets (
    ticket_id BIGINT NOT NULL AUTO_INCREMENT,
    date_time BIGINT NOT NULL,
    title VARCHAR(255) NOT NULL,
    type VARCHAR(6) NOT NULL,
    payload TEXT NOT NULL,
    comments TEXT,
    all_models TINYINT NOT NULL DEFAULT 0,
    PRIMARY KEY (ticket_id),
    CONSTRAINT chk_tickets_type
        CHECK (CAST(type AS BINARY) IN (_binary'manual', _binary'auto')),
    CONSTRAINT chk_tickets_all_models CHECK (all_models IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;

CREATE TABLE TicketModels (
    ticket_id BIGINT NOT NULL,
    model_id BIGINT NOT NULL,
    PRIMARY KEY (ticket_id, model_id),
    CONSTRAINT fk_ticketmodels_ticket FOREIGN KEY (ticket_id)
        REFERENCES Tickets(ticket_id) ON DELETE CASCADE,
    CONSTRAINT fk_ticketmodels_model FOREIGN KEY (model_id)
        REFERENCES Models(model_id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;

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

CREATE TABLE Reports (
    report_id BIGINT NOT NULL AUTO_INCREMENT,
    ticket_id BIGINT NOT NULL,
    executed_at BIGINT NOT NULL,
    duration_sec INT,
    status VARCHAR(4) NOT NULL,
    exit_code INT,
    output_log TEXT,
    error_log TEXT,
    comments TEXT,
    image_version VARCHAR(255) NOT NULL,
    laptop_model VARCHAR(255) NOT NULL,
    device_serial VARCHAR(255),
    executed_by VARCHAR(255) NOT NULL,
    PRIMARY KEY (report_id),
    CONSTRAINT chk_reports_status
        CHECK (CAST(status AS BINARY) IN (_binary'PASS', _binary'FAIL')),
    CONSTRAINT fk_reports_ticket
        FOREIGN KEY (ticket_id) REFERENCES Tickets(ticket_id),
    CONSTRAINT fk_reports_model FOREIGN KEY (laptop_model)
        REFERENCES Models(name) ON UPDATE CASCADE ON DELETE RESTRICT,
    INDEX idx_reports_ticket_id (ticket_id),
    INDEX idx_reports_executed_at (executed_at)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;

CREATE TABLE ReportEvidence (
    evidence_id BIGINT NOT NULL AUTO_INCREMENT,
    report_id BIGINT NOT NULL,
    file_type VARCHAR(10) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    mime_type VARCHAR(255),
    file_url TEXT NOT NULL,
    uploaded_at BIGINT NOT NULL,
    uploaded_by VARCHAR(255),
    PRIMARY KEY (evidence_id),
    CONSTRAINT chk_evidence_file_type
        CHECK (CAST(file_type AS BINARY) IN
            (_binary'TEXT', _binary'SCREENSHOT', _binary'BOTH')),
    CONSTRAINT fk_evidence_report
        FOREIGN KEY (report_id) REFERENCES Reports(report_id) ON DELETE CASCADE,
    INDEX idx_evidence_report_id (report_id)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;
