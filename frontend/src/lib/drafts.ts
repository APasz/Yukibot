import { validateRecording } from '../generated/recording-validator.js';
import type { Recording } from './types';

let database: Promise<IDBDatabase> | undefined;

function openDatabase(): Promise<IDBDatabase> {
  if (database) return database;
  const opening = new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open('yukibot-network-diagnostics', 1);
    let blocked = false;
    request.onupgradeneeded = () => request.result.createObjectStore('drafts');
    request.onsuccess = () => {
      const connection = request.result;
      if (blocked) {
        connection.close();
        return;
      }
      const forget = (): void => {
        if (database === opening) database = undefined;
      };
      connection.onclose = forget;
      connection.onversionchange = () => {
        connection.close();
        forget();
      };
      resolve(connection);
    };
    request.onerror = () => reject(request.error);
    request.onblocked = () => {
      blocked = true;
      reject(new Error('Browser storage is blocked by another open tab.'));
    };
  });
  database = opening;
  void opening.catch(() => {
    if (database === opening) database = undefined;
  });
  return opening;
}

export async function readDraft(userId: string): Promise<Recording | null> {
  const db = await openDatabase();
  return new Promise((resolve, reject) => {
    const request = db.transaction('drafts').objectStore('drafts').get(userId);
    request.onsuccess = () => {
      const value: unknown = request.result;
      if (value === undefined) return resolve(null);
      if (!validateRecording(value))
        return reject(new Error('The saved browser draft is invalid or from an older version.'));
      resolve(value);
    };
    request.onerror = () => reject(request.error);
  });
}

export async function writeDraft(userId: string, recording: Recording): Promise<void> {
  const db = await openDatabase();
  return new Promise((resolve, reject) => {
    const transaction = db.transaction('drafts', 'readwrite');
    transaction.objectStore('drafts').put(recording, userId);
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error);
    transaction.onabort = () =>
      reject(transaction.error ?? new Error('Browser storage write was cancelled.'));
  });
}
