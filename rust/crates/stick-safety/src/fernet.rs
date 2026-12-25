//! The Fernet format (AES-128-CBC with HMAC-SHA256), so the secret store the
//! Python build encrypted can be read and written back. The token layout is
//! version 0x80, 8 bytes of time, a 16-byte IV, the ciphertext, then the MAC.

use aes::cipher::block_padding::Pkcs7;
use aes::cipher::{BlockDecryptMut, BlockEncryptMut, KeyIvInit};
use base64::engine::general_purpose::URL_SAFE;
use base64::Engine as _;
use hmac::{Hmac, Mac};
use sha2::Sha256;

const VERSION: u8 = 0x80;
const HEADER: usize = 1 + 8 + 16;
const MAC_LEN: usize = 32;

/// `key` is the key file's text: 32 bytes in URL-safe base64.
fn split_key(key: &[u8]) -> Option<([u8; 16], [u8; 16])> {
    let raw = URL_SAFE.decode(key).ok()?;
    if raw.len() != 32 {
        return None;
    }
    let mut sign = [0u8; 16];
    let mut enc = [0u8; 16];
    sign.copy_from_slice(&raw[..16]);
    enc.copy_from_slice(&raw[16..]);
    Some((sign, enc))
}

pub fn new_key() -> Option<String> {
    Some(URL_SAFE.encode(crate::crypto::random_bytes(32).ok()?))
}

pub fn encrypt(key: &[u8], plain: &[u8], now: u64) -> Option<String> {
    let (sign, enc) = split_key(key)?;
    let iv: [u8; 16] = crate::crypto::random_bytes(16).ok()?.try_into().ok()?;
    let mut token = vec![VERSION];
    token.extend_from_slice(&now.to_be_bytes());
    token.extend_from_slice(&iv);
    token.extend(
        cbc::Encryptor::<aes::Aes128>::new(&enc.into(), &iv.into())
            .encrypt_padded_vec_mut::<Pkcs7>(plain),
    );
    let mut mac = Hmac::<Sha256>::new_from_slice(&sign).ok()?;
    mac.update(&token);
    token.extend_from_slice(&mac.finalize().into_bytes());
    Some(URL_SAFE.encode(token))
}

/// None for a wrong key or an altered token.
pub fn decrypt(key: &[u8], token: &str) -> Option<Vec<u8>> {
    let (sign, enc) = split_key(key)?;
    let raw = URL_SAFE.decode(token.trim()).ok()?;
    if raw.len() < HEADER + 16 + MAC_LEN || raw[0] != VERSION {
        return None;
    }
    let (signed, tag) = raw.split_at(raw.len() - MAC_LEN);
    let mut mac = Hmac::<Sha256>::new_from_slice(&sign).ok()?;
    mac.update(signed);
    mac.verify_slice(tag).ok()?;
    let iv: [u8; 16] = signed[9..HEADER].try_into().ok()?;
    cbc::Decryptor::<aes::Aes128>::new(&enc.into(), &iv.into())
        .decrypt_padded_vec_mut::<Pkcs7>(&signed[HEADER..])
        .ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    // Made by Python's `cryptography` with a made-up key and value.
    const KEY: &[u8] = b"AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=";
    const TOKEN: &str = "gAAAAABrLvea-xkYG-mlUSTA2H3JNeYbuFbBZnIjrV6OIzBYK21mpt73w9BovC706z_Q4_V_vlUCNOf18S6BTsMNaqDZ2Kdkkk_HdY4RnzVdIEE8zhhF21M6fRUt_d0WKYUmzOHJuYLr8elpMptSJSWG9nxKkxMr6Q==";

    #[test]
    fn reads_what_python_wrote_and_refuses_what_was_changed() {
        let plain = decrypt(KEY, TOKEN).expect("python's token");
        assert!(String::from_utf8(plain).unwrap().contains("made-up-value"));
        let mut altered = TOKEN.to_string();
        altered.replace_range(30..31, if &TOKEN[30..31] == "A" { "B" } else { "A" });
        assert!(decrypt(KEY, &altered).is_none());
        assert!(decrypt(new_key().unwrap().as_bytes(), TOKEN).is_none());
        let again = encrypt(KEY, b"round trip", 1).unwrap();
        assert_eq!(decrypt(KEY, &again).unwrap(), b"round trip");
    }
}
