CREATE TABLE IF NOT EXISTS users (
 id BIGINT PRIMARY KEY AUTO_INCREMENT,
 email VARCHAR(120) NOT NULL UNIQUE,
 nickname VARCHAR(64) NOT NULL,
 created_at DATETIME NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS categories (
 id INT PRIMARY KEY AUTO_INCREMENT,
 name VARCHAR(64) NOT NULL UNIQUE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS products (
 id BIGINT PRIMARY KEY AUTO_INCREMENT,
 category_id INT NOT NULL,
 name VARCHAR(120) NOT NULL,
 price DECIMAL(12,2) NOT NULL CHECK (price>0),
 status ENUM('active','inactive') NOT NULL DEFAULT 'active',
 INDEX idx_category_status(category_id,status),
 FOREIGN KEY(category_id) REFERENCES categories(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS inventory (
 product_id BIGINT PRIMARY KEY,
 initial_stock INT UNSIGNED NOT NULL,
 stock INT UNSIGNED NOT NULL,
 FOREIGN KEY(product_id) REFERENCES products(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS orders (
 id BIGINT PRIMARY KEY AUTO_INCREMENT,
 order_no VARCHAR(48) NOT NULL UNIQUE,
 user_id BIGINT NOT NULL,
 total_amount DECIMAL(14,2) NOT NULL CHECK (total_amount>0),
 status ENUM('pending','paid','completed','cancelled') NOT NULL,
 created_at DATETIME NOT NULL,
 INDEX idx_user_time(user_id,created_at),
 INDEX idx_status_time(status,created_at),
 FOREIGN KEY(user_id) REFERENCES users(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS order_items (
 order_id BIGINT NOT NULL,
 product_id BIGINT NOT NULL,
 quantity INT UNSIGNED NOT NULL CHECK(quantity>0),
 unit_price DECIMAL(12,2) NOT NULL CHECK(unit_price>0),
 PRIMARY KEY(order_id,product_id),
 FOREIGN KEY(order_id) REFERENCES orders(id),
 FOREIGN KEY(product_id) REFERENCES products(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS payments (
 id BIGINT PRIMARY KEY AUTO_INCREMENT,
 payment_no VARCHAR(48) NOT NULL UNIQUE,
 order_id BIGINT NOT NULL,
 amount DECIMAL(14,2) NOT NULL CHECK(amount>0),
 paid_at DATETIME NOT NULL,
 FOREIGN KEY(order_id) REFERENCES orders(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS inventory_logs (
 order_id BIGINT NOT NULL,
 product_id BIGINT NOT NULL,
 action ENUM('reserve','release') NOT NULL,
 delta INT NOT NULL,
 created_at DATETIME NOT NULL,
 PRIMARY KEY(order_id,product_id,action),
 FOREIGN KEY(order_id,product_id) REFERENCES order_items(order_id,product_id),
 FOREIGN KEY(product_id) REFERENCES inventory(product_id),
 CHECK ((action='reserve' AND delta<0) OR (action='release' AND delta>0))
) ENGINE=InnoDB;