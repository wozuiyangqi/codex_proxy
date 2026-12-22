-- GPTBot · MySQL 8+，仅用于空库。
-- 首次启动由应用生成本地初始化码并创建默认岗位群。
SET NAMES utf8mb4;

CREATE TABLE `users` (
  `id` int unsigned NOT NULL AUTO_INCREMENT,
  `username` varchar(32) NOT NULL,
  `password_hash` varchar(256) DEFAULT NULL,
  `templates_version` tinyint unsigned NOT NULL DEFAULT '0',
  `created` bigint NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `username` (`username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `sessions` (
  `digest` char(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  `user_id` int unsigned NOT NULL,
  `expires` bigint NOT NULL,
  PRIMARY KEY (`digest`),
  KEY `by_user` (`user_id`),
  KEY `by_expiry` (`expires`),
  CONSTRAINT `sessions_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `rooms` (
  `id` int unsigned NOT NULL AUTO_INCREMENT,
  `name` varchar(64) NOT NULL,
  `updated` bigint NOT NULL,
  `scenario` varchar(32) NOT NULL DEFAULT '',
  `owner_id` int unsigned NOT NULL,
  PRIMARY KEY (`id`),
  KEY `by_owner` (`owner_id`,`updated`,`id`),
  CONSTRAINT `rooms_ibfk_1` FOREIGN KEY (`owner_id`) REFERENCES `users` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `members` (
  `id` int unsigned NOT NULL AUTO_INCREMENT,
  `room` int unsigned NOT NULL,
  `name` varchar(32) NOT NULL,
  `role` varchar(48) NOT NULL,
  `avatar` tinyint unsigned NOT NULL,
  `prompt` text NOT NULL,
  `model` varchar(100) NOT NULL DEFAULT '',
  `effort` varchar(16) NOT NULL DEFAULT '',
  PRIMARY KEY (`id`),
  UNIQUE KEY `name_in_room` (`room`,`name`),
  CONSTRAINT `members_ibfk_1` FOREIGN KEY (`room`) REFERENCES `rooms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE `messages` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `room` int unsigned NOT NULL,
  `batch` char(36) NOT NULL,
  `step` tinyint unsigned NOT NULL,
  `member` int unsigned DEFAULT NULL,
  `name` varchar(64) NOT NULL,
  `role` varchar(64) NOT NULL,
  `avatar` tinyint NOT NULL,
  `content` mediumtext NOT NULL,
  `status` varchar(16) NOT NULL,
  `detail` varchar(320) NOT NULL DEFAULT '',
  `created` bigint NOT NULL,
  `model` varchar(100) NOT NULL DEFAULT '',
  `thread_id` varchar(96) DEFAULT NULL,
  `turn_id` varchar(96) DEFAULT NULL,
  `chunks` int unsigned NOT NULL DEFAULT '0',
  PRIMARY KEY (`id`),
  KEY `by_room` (`room`,`id`),
  KEY `by_batch` (`room`,`batch`),
  CONSTRAINT `messages_ibfk_1` FOREIGN KEY (`room`) REFERENCES `rooms` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

START TRANSACTION;

INSERT INTO `users` (`id`, `username`, `created`) VALUES (1, 'owner', 0);

COMMIT;
