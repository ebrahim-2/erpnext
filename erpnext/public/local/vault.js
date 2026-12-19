// The working set and the outbox share one authenticated record. The revision check
// prevents a suspended or restored tab from overwriting a newer local commit.
const codec = new TextEncoder();
const store = "profiles";

export async function openDatabase() {
	return new Promise((resolve, reject) => {
		const request = indexedDB.open("erpnext-local-sales", 1);
		request.onupgradeneeded = () => request.result.createObjectStore(store);
		request.onsuccess = () => resolve(request.result);
		request.onerror = () => reject(request.error);
	});
}

export function read(db, id) {
	return new Promise((resolve, reject) => {
		const table = db.transaction(store).objectStore(store);
		const request = id ? table.get(id) : table.getAllKeys();
		request.onsuccess = () =>
			resolve(id ? request.result : request.result.filter((key) => typeof key === "string"));
		request.onerror = () => reject(request.error);
	});
}

async function deriveKey(passphrase, salt) {
	const material = await crypto.subtle.importKey("raw", codec.encode(passphrase), "PBKDF2", false, [
		"deriveKey",
	]);
	return crypto.subtle.deriveKey(
		{ name: "PBKDF2", hash: "SHA-256", iterations: 600000, salt },
		material,
		{ name: "AES-GCM", length: 256 },
		false,
		["encrypt", "decrypt"]
	);
}

// Use a distinct authentication context so a backup cannot be mistaken for a local
// database record, or opened on a different site sharing the same account name.
const backupContext = codec.encode("erpnext:pending:v1:" + location.origin);
const maxBytes = 64 * 1024 * 1024;

export async function openBackup(file, passphrase) {
	if (file.size <= 44 || file.size > maxBytes) throw new RangeError("backup size");
	const bytes = new Uint8Array(await file.arrayBuffer());
	const key = await deriveKey(passphrase, bytes.subarray(0, 16));
	const decrypted = await crypto.subtle.decrypt(
		{ name: "AES-GCM", iv: bytes.subarray(16, 28), additionalData: backupContext },
		key,
		bytes.subarray(28)
	);
	return JSON.parse(new TextDecoder().decode(decrypted));
}

// Store the encrypted outbox separately so corruption of a large catalog does not
// also prevent recovery of pending vouchers. Both records share one transaction.
export async function rescue(db, id, passphrase) {
	const copy = await read(db, ["pending", id]);
	if (!copy) return null;
	await openBackup(copy.file, passphrase);
	return copy;
}

export async function unlock(db, id, passphrase, initial) {
	const old = await read(db, id);
	if (Boolean(initial) === Boolean(old)) throw new Error("profile");
	const salt = old?.salt || crypto.getRandomValues(new Uint8Array(16));
	const key = await deriveKey(passphrase, salt);
	const additionalData = codec.encode("sales:v1:" + id);
	const state = old
		? JSON.parse(
				new TextDecoder().decode(
					await crypto.subtle.decrypt(
						{ name: "AES-GCM", iv: old.iv, additionalData },
						key,
						old.data
					)
				)
		  )
		: initial;
	if (state.version !== 1) throw new Error("version");
	let lastPending;
	let revision = old?.revision || 0;
	let tail = Promise.resolve();
	async function update(change) {
		const next = structuredClone(state);
		change(next);
		const pending = next.queue.filter((q) => !q.invoice && !q.resolved).map((q) => q.body);
		const snapshot = JSON.stringify(pending);
		const changed = snapshot !== lastPending;
		const copy = changed && pending.length ? await seal(pending, snapshot) : null;
		const iv = crypto.getRandomValues(new Uint8Array(12));
		const data = await crypto.subtle.encrypt(
			{ name: "AES-GCM", iv, additionalData },
			key,
			codec.encode(JSON.stringify(next))
		);
		await new Promise((resolve, reject) => {
			const tx = db.transaction(store, "readwrite", { durability: "strict" });
			tx.oncomplete = resolve;
			tx.onabort = () => reject(tx.error || new Error("stale"));
			const table = tx.objectStore(store);
			const request = table.get(id);
			request.onsuccess = () => {
				if ((request.result?.revision || 0) !== revision) return tx.abort();
				if (changed) {
					if (copy) table.put(copy, ["pending", id]);
					else table.delete(["pending", id]);
				}
				table.put({ salt, iv, data, revision: revision + 1 }, id);
			};
		});
		lastPending = snapshot;
		revision++;
		Object.assign(state, next);
	}
	// Guard a user-initiated save while encryption and the durable transaction finish.
	function leave(event) {
		event.preventDefault();
		event.returnValue = true;
	}
	let saving = 0;
	function commit(change, userSave = false) {
		if (userSave && ++saving === 1) window.addEventListener("beforeunload", leave);
		const result = tail.then(() => update(change));
		tail = result.catch(() => {});
		if (!userSave) return result;
		return result.finally(() => {
			if (--saving === 0) window.removeEventListener("beforeunload", leave);
		});
	}
	if (initial) await commit(() => {});
	async function backup() {
		await tail;
		const pending = state.queue
			.filter((item) => !item.invoice && !item.resolved)
			.map((item) => item.body);
		if (!pending.length) return null;
		return seal(pending, JSON.stringify(pending));
	}
	async function seal(pending, snapshot) {
		const bytes = codec.encode(snapshot);
		// Salt, IV and authentication tag take 16 + 12 + 16 bytes.
		if (bytes.length + 44 > maxBytes) throw new RangeError("backup size");
		const iv = crypto.getRandomValues(new Uint8Array(12));
		const encrypted = await crypto.subtle.encrypt(
			{ name: "AES-GCM", iv, additionalData: backupContext },
			key,
			bytes
		);
		return {
			file: new Blob([salt, iv, encrypted], { type: "application/octet-stream" }),
			count: pending.length,
		};
	}
	return { state, commit, backup };
}
