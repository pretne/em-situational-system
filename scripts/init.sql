-- ============================================================================
-- PostgreSQL 初始化脚本
-- ============================================================================
-- 此脚本在 Docker 容器首次启动时执行

-- 启用必要的扩展
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";

-- 为了兼容性，如果应用使用其他扩展可在此添加
-- CREATE EXTENSION IF NOT EXISTS "hstore";
-- CREATE EXTENSION IF NOT EXISTS "postgis";

-- 设置时区
SET timezone = 'UTC';

-- 创建应用用户（如需要额外权限）
-- 注意：基础用户已在 POSTGRES_USER 中创建

-- 记录初始化完成
-- SELECT 'PostgreSQL initialization completed successfully' as status;
