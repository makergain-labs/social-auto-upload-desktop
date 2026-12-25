"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { safeStorage } = require("electron");

function secretsDir(sadouHome) {
  return path.join(sadouHome, "secrets");
}

function secretFilePath(sadouHome, account) {
  const hash = crypto.createHash("sha256").update(String(account)).digest("hex");
  return path.join(secretsDir(sadouHome), `${hash}.enc`);
}

function ensurePrivateDir(dirPath) {
  fs.mkdirSync(dirPath, { recursive: true, mode: 0o700 });
  if (process.platform !== "win32") {
    try {
      fs.chmodSync(dirPath, 0o700);
    } catch {
      // ignore chmod errors on unsupported filesystems
    }
  }
}

function isSupported() {
  try {
    return Boolean(safeStorage && safeStorage.isEncryptionAvailable());
  } catch {
    return false;
  }
}

function assertEncryptionAvailable() {
  if (!isSupported()) {
    throw new Error("当前系统加密凭据库不可用，已拒绝以明文方式存储密钥");
  }
}

function keychainSet(sadouHome, account, secret) {
  assertEncryptionAvailable();
  const key = String(account || "").trim();
  if (!key) throw new Error("凭据条目名称不能为空");
  const dir = secretsDir(sadouHome);
  ensurePrivateDir(dir);
  const encrypted = safeStorage.encryptString(String(secret ?? ""));
  const fp = secretFilePath(sadouHome, key);
  const tmp = `${fp}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, encrypted, { mode: 0o600 });
  if (process.platform !== "win32") {
    try {
      fs.chmodSync(tmp, 0o600);
    } catch {
      // ignore
    }
  }
  fs.renameSync(tmp, fp);
  if (process.platform !== "win32") {
    try {
      fs.chmodSync(fp, 0o600);
    } catch {
      // ignore
    }
  }
}

function keychainGet(sadouHome, account) {
  assertEncryptionAvailable();
  const key = String(account || "").trim();
  if (!key) throw new Error("凭据条目名称不能为空");
  const fp = secretFilePath(sadouHome, key);
  if (!fs.existsSync(fp)) {
    throw new Error("系统凭据库未找到该条目");
  }
  const encrypted = fs.readFileSync(fp);
  return safeStorage.decryptString(encrypted);
}

function keychainDelete(sadouHome, account) {
  const key = String(account || "").trim();
  if (!key) return;
  const fp = secretFilePath(sadouHome, key);
  if (fs.existsSync(fp)) {
    fs.unlinkSync(fp);
  }
}

module.exports = {
  isSupported,
  keychainSet,
  keychainGet,
  keychainDelete,
};
