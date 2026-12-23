-- Local staging MySQL tenants: two schemas with least-privilege users.
-- MySQL has no row-level security, so tenant isolation is schema plus grants.
CREATE DATABASE IF NOT EXISTS warehouse_a;
CREATE DATABASE IF NOT EXISTS warehouse_b;

CREATE USER IF NOT EXISTS 'tenant_a'@'%' IDENTIFIED BY 'tenant_a_password';
CREATE USER IF NOT EXISTS 'tenant_b'@'%' IDENTIFIED BY 'tenant_b_password';

CREATE TABLE IF NOT EXISTS warehouse_a.orders (
  id INT PRIMARY KEY,
  amount DECIMAL(10, 2) NOT NULL
);
CREATE TABLE IF NOT EXISTS warehouse_b.orders (
  id INT PRIMARY KEY,
  amount DECIMAL(10, 2) NOT NULL
);

INSERT INTO warehouse_a.orders (id, amount)
VALUES (1, 10.00), (2, 20.00)
ON DUPLICATE KEY UPDATE amount = VALUES(amount);
INSERT INTO warehouse_b.orders (id, amount)
VALUES (9, 90.00)
ON DUPLICATE KEY UPDATE amount = VALUES(amount);

GRANT SELECT ON warehouse_a.* TO 'tenant_a'@'%';
GRANT SELECT ON warehouse_b.* TO 'tenant_b'@'%';
FLUSH PRIVILEGES;
