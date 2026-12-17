-- Sample Development Database Schema & Synthetic Seed Data
-- Run against PostgreSQL before running live backups:
--   psql -U postgres -c "CREATE DATABASE company_db;"
--   psql -U postgres -d company_db -f database/sample_company_db.sql

CREATE TABLE IF NOT EXISTS employees (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(150) UNIQUE NOT NULL,
    department VARCHAR(80) NOT NULL DEFAULT 'Engineering',
    salary NUMERIC(10, 2) NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS departments (
    id SERIAL PRIMARY KEY,
    code VARCHAR(16) UNIQUE NOT NULL,
    name VARCHAR(100) NOT NULL,
    budget NUMERIC(12, 2) NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS audit_events (
    id SERIAL PRIMARY KEY,
    event_type VARCHAR(64) NOT NULL,
    description TEXT NOT NULL,
    recorded_at TIMESTAMP WITHOUT TIME ZONE DEFAULT NOW()
);

INSERT INTO departments (code, name, budget)
VALUES
    ('ENG', 'Engineering', 450000.00),
    ('OPS', 'Cloud & DevOps', 250000.00),
    ('FIN', 'Finance', 180000.00)
ON CONFLICT (code) DO NOTHING;

INSERT INTO employees (name, email, department, salary)
VALUES
    ('Rahul Sharma', 'rahul@example.com', 'Engineering', 35000.00),
    ('Amit Verma', 'amit@example.com', 'Cloud & DevOps', 45000.00),
    ('Priya Nair', 'priya@example.com', 'Engineering', 52000.00),
    ('Sneha Patel', 'sneha@example.com', 'Finance', 41000.00)
ON CONFLICT (email) DO NOTHING;

INSERT INTO audit_events (event_type, description)
VALUES
    ('SEED_INIT', 'Initial synthetic employee and department records created for backup testing.');
