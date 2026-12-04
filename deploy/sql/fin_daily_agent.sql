-- Prepared 2026-11-10. Schema only; no credentials or user data.

-- Runtime must be adapted to this user-ID schema before switching databases.

CREATE DATABASE IF NOT EXISTS `fin_daily_agent` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE `fin_daily_agent`;

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `fin_article` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '主键',
  `article_type` tinyint(1) NOT NULL DEFAULT '1' COMMENT '1财经2Ai',
  `batch_no` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '抓取批次号',
  `request_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '第三方接口RequestId',
  `third_id` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '第三方结果ID（如r1）',
  `sort_id` int NOT NULL DEFAULT '0' COMMENT '第三方排序号',
  `title` varchar(512) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '标题',
  `title_new` varchar(512) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '清洗后的文章标题',
  `site_name` varchar(255) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '来源站点',
  `source_url` varchar(1024) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '原文链接',
  `url_hash` char(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '去重哈希（url或title+site的MD5）',
  `snippet` varchar(1024) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '摘要片段',
  `summary` text COLLATE utf8mb4_unicode_ci COMMENT '内容概述',
  `content` mediumtext COLLATE utf8mb4_unicode_ci COMMENT '正文全文',
  `content_new` mediumtext COLLATE utf8mb4_unicode_ci COMMENT '清洗后的全文',
  `publish_time` datetime NOT NULL DEFAULT '1970-01-01 00:00:00' COMMENT '发布时间',
  `logo_url` varchar(1024) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '站点LOGO',
  `rank_score` decimal(10,4) NOT NULL DEFAULT '0.0000' COMMENT '相关性得分',
  `auth_info_des` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '权威性描述',
  `auth_info_level` tinyint unsigned NOT NULL DEFAULT '0' COMMENT '权威性等级',
  `fetch_date` date NOT NULL DEFAULT '1970-01-01' COMMENT '抓取日期（日报/周报按此过滤）',
  `main_tag_id` bigint unsigned NOT NULL DEFAULT '0' COMMENT '主标签ID（模型打标的最高置信度标签，0为待处理）',
  `es_sync_status` tinyint unsigned NOT NULL DEFAULT '0' COMMENT 'ES同步状态：0未同步 1已同步 2失败',
  `is_deleted` tinyint unsigned NOT NULL DEFAULT '0' COMMENT '逻辑删除：0否 1是',
  `plan_score` int DEFAULT '0' COMMENT '分值',
  `content_length_new` int DEFAULT '0' COMMENT '清洗后的文章长度',
  `content_length` int DEFAULT '0' COMMENT '文章长度',
  `is_select` tinyint(1) NOT NULL DEFAULT '0' COMMENT '0未被选中 1日报选中',
  `read_time` int DEFAULT '0' COMMENT '阅读时间 单位秒',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
  `category` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '',
  `keyword` varchar(255) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '',
  `rewritten` smallint NOT NULL DEFAULT '0',
  `source_type` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'unknown',
  `quality_score` smallint DEFAULT NULL,
  `quality_reason` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_url_hash` (`url_hash`),
  KEY `idx_batch_no` (`batch_no`),
  KEY `idx_es_sync` (`es_sync_status`),
  KEY `idx_fetch_date` (`fetch_date`),
  KEY `idx_publish_time` (`publish_time`),
  KEY `idex_is_select` (`is_select`),
  KEY `idx_deleted_sort` (`is_deleted`,`sort_id`,`id`),
  KEY `ix_fin_article_category_visible_publish` (`category`,`is_deleted`,`publish_time`,`id`),
  KEY `idx_main_tag` (`main_tag_id`,`fetch_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='财经资讯文章主表';

CREATE TABLE IF NOT EXISTS `fin_day_category_report` (
  `id` int unsigned NOT NULL AUTO_INCREMENT COMMENT '主键',
  `article_type` tinyint DEFAULT NULL COMMENT '文章类型 1财经日报',
  `report_date` date NOT NULL COMMENT '日报日期',
  `kind` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '场次：morning/noon/evening',
  `category` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '财经分类：macro/bank/ins/sec',
  `generated_at` datetime DEFAULT NULL COMMENT '生成时间',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='审核后财经早午晚分类日报；仅article_type=1，AI不写此表';

CREATE TABLE IF NOT EXISTS `fin_day_category_report_article` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '主键',
  `report_id` int unsigned NOT NULL COMMENT '逻辑关联fin_day_category_report.id',
  `article_id` int unsigned NOT NULL COMMENT '逻辑关联fin_article.id，仅允许article_type=1且审核通过',
  `sort_no` smallint unsigned NOT NULL COMMENT '展示顺序，从1开始连续递增',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='财经场次分类日报与文章关系；sort_no为权威展示顺序';

CREATE TABLE IF NOT EXISTS `fin_day_report` (
  `report_date` date NOT NULL COMMENT '日报日期',
  `kind` varchar(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '日报场次：morning/noon/evening',
  `article_type` smallint NOT NULL COMMENT '文章类型',
  `status` varchar(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'pending/generating/generated/classified/failed',
  `error` varchar(1024) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '最近一次失败原因',
  `attempts` int NOT NULL COMMENT '当天当场次已认领的生成尝试次数',
  `active` smallint NOT NULL COMMENT '生成认领标志：1=已认领或执行中，0=未占用',
  `last_attempt` datetime DEFAULT NULL COMMENT '最近一次生成认领时间',
  `cache_json` longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci COMMENT '搜索检查点缓存（已完成关键词及资讯）',
  `started_at` datetime DEFAULT NULL COMMENT '本次生成开始时间',
  `finished_at` datetime DEFAULT NULL COMMENT '本次生成结束时间',
  `created_at` datetime NOT NULL COMMENT '创建时间',
  `updated_at` datetime NOT NULL COMMENT '更新时间',
  PRIMARY KEY (`report_date`,`kind`,`article_type`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='日报场次状态、生成预算与搜索检查点';

CREATE TABLE IF NOT EXISTS `fin_report_config` (
  `key` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `value` longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `remark` varchar(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '配置中文名称/备注',
  `updated_at` datetime NOT NULL,
  PRIMARY KEY (`key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `fin_schema_migration` (
  `id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `source_database` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `snapshot_digest` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `result_json` longtext COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_at` datetime NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='新库初始化回执，防止重复导入或覆盖现有数据';

CREATE TABLE IF NOT EXISTS `fin_ui_conversation_turn` (
  `id` int NOT NULL AUTO_INCREMENT,
  `conversation_id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `turn_key` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `payload` longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_ui_conversation_turn` (`conversation_id`,`turn_key`),
  KEY `ix_ui_conversation_turn_page` (`conversation_id`,`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `fin_user` (
  `id` varchar(36) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '本站稳定 UUID，框架执行及业务关联标识',
  `platform` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '认证来源：hzy/local 等',
  `external_user_id` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '平台认证返回的用户 ID',
  `username` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '仅本地管理账户使用的登录名',
  `nickname` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `avatar` varchar(1024) COLLATE utf8mb4_unicode_ci NOT NULL,
  `phone` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '可变资料，不作为用户主键',
  `system_role` varchar(32) COLLATE utf8mb4_unicode_ci NOT NULL,
  `status` varchar(16) COLLATE utf8mb4_unicode_ci NOT NULL,
  `password_hash` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `needs_setup` smallint NOT NULL,
  `token_version` int NOT NULL,
  `created_at` datetime(6) NOT NULL,
  `last_login_at` datetime(6) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_fin_user_platform_subject` (`platform`,`external_user_id`),
  UNIQUE KEY `username` (`username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='平台身份权威下的本站用户账户；不保存邮箱，不保存平台积分余额';

CREATE TABLE IF NOT EXISTS `fin_wechat_visitor` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `app_id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '微信公众号 AppID',
  `openid` varchar(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '当前公众号下的用户 OpenID',
  `unionid` varchar(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '微信开放平台 UnionID，可为空字符串',
  `nickname` varchar(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '微信用户昵称',
  `avatar` varchar(1024) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '微信用户头像地址',
  `created_at` datetime NOT NULL COMMENT '访客资料创建时间',
  `updated_at` datetime NOT NULL COMMENT '访客资料更新时间',
  `last_authorized_at` datetime NOT NULL COMMENT '最近一次微信授权时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_fin_wechat_visitor_openid` (`app_id`,`openid`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='微信授权访客资料';

CREATE TABLE IF NOT EXISTS `fin_chat_submission` (
  `id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `fingerprint` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `status` varchar(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `cost` int NOT NULL,
  `run_id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_at` datetime NOT NULL,
  `user_id` varchar(36) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_fin_chat_submission_user_id` (`user_id`),
  CONSTRAINT `fin_chat_submission_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `fin_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `fin_credit_record` (
  `id` int NOT NULL AUTO_INCREMENT,
  `scene` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `amount` int NOT NULL,
  `ref_id` varchar(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `balance_after` int DEFAULT NULL,
  `remark` varchar(256) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_at` datetime NOT NULL,
  `user_id` varchar(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci DEFAULT NULL COMMENT '本地账户UUID(目标锚)',
  PRIMARY KEY (`id`),
  KEY `ix_fin_credit_record_created_at` (`created_at`),
  KEY `ix_fin_credit_record_user_id` (`user_id`),
  CONSTRAINT `fin_credit_record_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `fin_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `fin_hzy_token` (
  `access_enc` varchar(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'accessToken Fernet密文(实测<=140字符)',
  `refresh_enc` varchar(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'refreshToken Fernet密文',
  `access_exp` datetime NOT NULL,
  `refresh_exp` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `last_refresh_at` datetime DEFAULT NULL COMMENT '最近一次成功刷新',
  `refresh_fail_at` datetime DEFAULT NULL COMMENT '最近一次刷新硬失败(=真过期)',
  `refresh_fail_msg` varchar(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '刷新失败原因',
  `user_id` varchar(36) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '本地账户UUID(目标锚)',
  PRIMARY KEY (`user_id`),
  KEY `ix_fin_hzy_token_user_id` (`user_id`),
  CONSTRAINT `fin_hzy_token_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `fin_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `fin_push_task` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `user_id` varchar(36) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '本地用户 ID',
  `kind` varchar(10) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '场次：morning/noon/evening',
  `short_code` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '短码',
  `category_report_ids` varchar(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '推送分类日报ID',
  `url` varchar(1024) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT 'H5目标地址',
  `report_date` date NOT NULL COMMENT '日报日期',
  `status` varchar(10) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT 'pending/sent/failed',
  `attempts` int NOT NULL COMMENT '已尝试发送次数',
  `error_msg` varchar(500) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '最近一次失败原因',
  `sent_at` datetime DEFAULT NULL COMMENT '发送成功时间',
  `created_at` datetime DEFAULT NULL COMMENT '创建时间',
  `updated_at` datetime DEFAULT NULL COMMENT '更新时间',
  `title` varchar(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT '' COMMENT '推送标题',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_push_task_short_code` (`short_code`),
  UNIQUE KEY `uq_push_task_user_kind_date` (`user_id`,`kind`,`report_date`),
  KEY `ix_fin_push_task_id` (`id`),
  KEY `ix_fin_push_task_report_date` (`report_date`),
  KEY `ix_fin_push_task_user_id` (`user_id`),
  CONSTRAINT `fin_push_task_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `fin_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `fin_share` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `share_id` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '分享业务唯一标识',
  `owner_user_id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '分享人用户 ID',
  `title` varchar(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '分享页标题',
  `summary` text CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci COMMENT '分享页阅读摘要',
  `report_date` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '日报展示日期',
  `template` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '分享页模板标识',
  `share_url` varchar(1024) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '公开分享页完整地址',
  `image_url` varchar(1024) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '分享长图完整地址',
  `created_at` datetime NOT NULL COMMENT '分享创建时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `share_id` (`share_id`),
  KEY `ix_fin_share_owner_user_id` (`owner_user_id`),
  CONSTRAINT `fin_share_ibfk_1` FOREIGN KEY (`owner_user_id`) REFERENCES `fin_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='财经日报分享记录';

CREATE TABLE IF NOT EXISTS `fin_subscription` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '主键ID',
  `user_id` varchar(36) COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '本地用户 ID',
  `categories` varchar(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订阅类别 CSV，如 macro,bank,ins（合法值 macro/bank/ins/sec）',
  `kinds` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '订阅场次 CSV，如 morning,evening（合法值 morning/noon/evening）',
  `enabled` smallint NOT NULL COMMENT '1 订阅中 / 0 已取消（取消不删行）',
  `created_at` datetime DEFAULT NULL COMMENT '创建时间',
  `updated_at` datetime DEFAULT NULL COMMENT '更新时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `ix_fin_subscription_user_id` (`user_id`),
  KEY `ix_fin_subscription_id` (`id`),
  CONSTRAINT `fin_subscription_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `fin_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `fin_template_order` (
  `id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `fingerprint` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `status` varchar(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `cost` int NOT NULL,
  `result_json` longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci,
  `user_id` varchar(36) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_fin_template_order_user_id` (`user_id`),
  CONSTRAINT `fin_template_order_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `fin_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `fin_ui_conversation` (
  `id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `title` varchar(160) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `thread_id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL,
  `updated_at` datetime NOT NULL,
  `user_id` varchar(36) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_fin_ui_conversation_user_id` (`user_id`),
  KEY `ix_ui_conversation_owner_updated` (`user_id`,`updated_at`),
  CONSTRAINT `fin_ui_conversation_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `fin_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `fin_user_preference` (
  `user_id` varchar(36) COLLATE utf8mb4_unicode_ci NOT NULL,
  `key` varchar(40) COLLATE utf8mb4_unicode_ci NOT NULL,
  `value` json DEFAULT NULL,
  PRIMARY KEY (`user_id`,`key`),
  CONSTRAINT `fin_user_preference_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `fin_user` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='本站用户配置，按用户与配置键独立保存';

CREATE TABLE IF NOT EXISTS `fin_share_article` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `share_id` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '分享业务唯一标识',
  `article_id` bigint unsigned NOT NULL COMMENT '关联资讯文章 ID',
  `category` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '分享时的资讯栏目名称',
  `sort_order` int NOT NULL COMMENT '文章在分享页中的排序号',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_fin_share_article` (`share_id`,`article_id`),
  KEY `ix_fin_share_article_order` (`share_id`,`sort_order`),
  KEY `ix_fin_share_article_article_id` (`article_id`),
  CONSTRAINT `fin_share_article_ibfk_1` FOREIGN KEY (`share_id`) REFERENCES `fin_share` (`share_id`) ON DELETE CASCADE,
  CONSTRAINT `fin_share_article_ibfk_2` FOREIGN KEY (`article_id`) REFERENCES `fin_article` (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='分享与资讯文章关联';

CREATE TABLE IF NOT EXISTS `fin_share_click` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `share_id` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '分享业务唯一标识',
  `visitor_id` int DEFAULT NULL COMMENT '微信访客 ID，匿名访问为空',
  `clicked_at` datetime NOT NULL COMMENT '分享页打开时间',
  `article_id` bigint unsigned DEFAULT NULL COMMENT '资讯文章 ID，分享首页访问为空',
  PRIMARY KEY (`id`),
  KEY `ix_fin_share_click_visitor_article` (`visitor_id`,`share_id`,`article_id`,`clicked_at`),
  KEY `ix_fin_share_click_share_time` (`share_id`,`clicked_at`),
  KEY `ix_fin_share_click_visitor_id` (`visitor_id`),
  KEY `ix_fin_share_click_clicked_at` (`clicked_at`),
  CONSTRAINT `fin_share_click_ibfk_1` FOREIGN KEY (`visitor_id`) REFERENCES `fin_wechat_visitor` (`id`),
  CONSTRAINT `fin_share_click_ibfk_2` FOREIGN KEY (`share_id`) REFERENCES `fin_share` (`share_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='分享页访问点击明细';

CREATE TABLE IF NOT EXISTS `fin_share_unlock` (
  `id` int NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `owner_user_id` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '解锁权益所属用户 ID',
  `share_id` varchar(32) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '发起解锁的分享业务标识',
  `mode` varchar(16) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '解锁方式：single=本条永久，day=当日不限次',
  `scope_key` varchar(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '权益范围键：单次为分享 ID，当日为日期',
  `unlock_date` varchar(10) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NOT NULL COMMENT '解锁发生日期，格式 YYYY-MM-DD',
  `created_at` datetime NOT NULL COMMENT '解锁权益创建时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_fin_share_unlock_scope` (`owner_user_id`,`mode`,`scope_key`),
  KEY `share_id` (`share_id`),
  KEY `ix_fin_share_unlock_owner_date` (`owner_user_id`,`unlock_date`),
  KEY `ix_fin_share_unlock_owner_user_id` (`owner_user_id`),
  CONSTRAINT `fin_share_unlock_ibfk_1` FOREIGN KEY (`owner_user_id`) REFERENCES `fin_user` (`id`),
  CONSTRAINT `fin_share_unlock_ibfk_2` FOREIGN KEY (`share_id`) REFERENCES `fin_share` (`share_id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='分享统计数据解锁权益';
