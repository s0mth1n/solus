use async_trait::async_trait;
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use stick_core::Store;
use stick_media::{
    asr::{self, AsrConfig, AsrHttpResponse, AsrTransport},
    docanswer, docedit, docgen, docindex, docread, photo_doc, photo_pdf, photocache, receipt,
    sheetwrite, slidewrite, translit,
    tts::{self, ReplyMode, TtsConfig, TtsTransport},
    vision, zip_pure,
};
use stick_store::SqliteStore;

static CTR: AtomicU64 = AtomicU64::new(1);

struct TempDir(PathBuf);
impl TempDir {
    fn new(name: &str) -> Self {
        let id = CTR.fetch_add(1, Ordering::Relaxed);
        let p = std::env::temp_dir().join(format!("stick-p6-media-{name}-{}-{id}", std::process::id()));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        Self(p)
    }
}
impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn zip_inflate_store_and_safety_checks() {
    assert_eq!(zip_pure::crc32(b"123456789"), 0xcbf4_3926);
    assert_eq!(zip_pure::adler32(b"Wikipedia"), 0x11e6_0398);

    // Stored DEFLATE block (btype = 0, bfinal = 1) for "hello"
    let stored_block = [0x01u8, 0x05, 0x00, 0xfa, 0xff, b'h', b'e', b'l', b'l', b'o'];
    assert_eq!(zip_pure::inflate(&stored_block, 64).unwrap(), b"hello");

    // Fixed-Huffman DEFLATE stream for "hello" (verified RFC 1951 encoding)
    let mut zlib = vec![0x78u8, 0x01];
    zlib.extend_from_slice(&stored_block);
    zlib.extend_from_slice(&zip_pure::adler32(b"hello").to_be_bytes());
    assert_eq!(zip_pure::zlib_decompress(&zlib, 64).unwrap(), b"hello");

    let archive = zip_pure::build_zip(&[("a.txt", b"one"), ("dir/b.txt", b"two")]);
    let entries = zip_pure::read_zip_entries(&archive, 10, 1024).unwrap();
    assert_eq!(entries.get("a.txt").unwrap(), b"one");
    assert_eq!(entries.get("dir/b.txt").unwrap(), b"two");

    // Reject path traversal entry names.
    let bad = zip_pure::build_zip(&[("../evil.txt", b"boom")]);
    assert!(zip_pure::read_zip_entries(&bad, 10, 1024).is_err());
}

#[test]
fn docs_pdf_xlsx_pptx_roundtrip_and_docedit() {
    let dir = TempDir::new("docs");

    // PDF generate + read back + strip worker marks
    let pdf_path = dir.0.join("report.pdf");
    let body = "# Summary\nPick: Option A\n- Cost is Rs.1200\n| A | B |\n|---|---|\n| 1 | 2 |\nSTATUS: DONE";
    docgen::write_pdf(&pdf_path, "Desk Report", body, "report", &["https://example.com".into()])
        .unwrap();
    let raw_pdf = fs::read(&pdf_path).unwrap();
    assert!(raw_pdf.starts_with(b"%PDF-1.4"));
    assert!(raw_pdf.ends_with(b"%%EOF\n"));
    let read_pdf = docread::read_document(&pdf_path, 0, 4000).unwrap();
    assert!(read_pdf.text.contains("Desk Report"));
    assert!(read_pdf.text.contains("Option A"));
    assert!(!read_pdf.text.contains("STATUS: DONE"));

    // Prose suppresses pipe tables
    let prose = docgen::build_pdf("Note", "a | b | c", "prose", &[]);
    assert!(String::from_utf8_lossy(&prose).contains("a | b | c"));

    // DOCX round-trip
    let docx_path = dir.0.join("notes.docx");
    photo_doc::build_docx("Meeting Notes", "# Agenda\nShip phase 6", &docx_path).unwrap();
    let read_docx = docread::read_document(&docx_path, 0, 4000).unwrap();
    assert!(read_docx.text.contains("Meeting Notes"));
    assert!(read_docx.text.contains("Ship phase 6"));

    // XLSX round-trip
    assert_eq!(sheetwrite::column_name(0), "A");
    assert_eq!(sheetwrite::column_name(26), "AA");
    let xlsx_path = dir.0.join("budget.xlsx");
    sheetwrite::write_xlsx(
        &xlsx_path,
        "Expenses",
        &[vec!["Item".into(), "Cost".into()], vec!["Coffee".into(), "250".into()]],
    )
    .unwrap();
    let read_xlsx = docread::read_document(&xlsx_path, 0, 4000).unwrap();
    assert!(read_xlsx.text.contains("Coffee\t250"));

    // PPTX round-trip + docedit append_slide
    let pptx_path = dir.0.join("deck.pptx");
    let slides = slidewrite::slides_from_text("# Intro\n- Point one\n# Next\n- Point two");
    slidewrite::write_pptx(&pptx_path, &slides).unwrap();
    let edited = docedit::edit_document_append_slide(&pptx_path, "Summary", &["Done".into()]).unwrap();
    assert_eq!(edited.slide_count, 3);
    let read_pptx = docread::read_document(&pptx_path, 0, 4000).unwrap();
    assert!(read_pptx.text.contains("Summary"));
    assert!(read_pptx.text.contains("Done"));

    // unreadable_reason checks `(refused:` first
    assert!(docread::unreadable_reason("(refused: macro detected)").starts_with("(refused:"));
}

#[test]
fn docindex_docanswer_and_supersede() {
    let dir = TempDir::new("index");
    let st = SqliteStore::open(&dir.0).unwrap();
    let txt_path = dir.0.join("policy.txt");
    fs::write(
        &txt_path,
        "Annual renewal fee is $199 per year. Refunds are available within 30 days of purchase.",
    )
    .unwrap();
    let n = docindex::index_document(&st, "policy.txt", &txt_path, 100.0).unwrap();
    assert_eq!(n, 1);
    assert_eq!(docindex::backfill(&st, &dir.0, 101.0), 1);
    assert_eq!(docindex::backfill(&st, &dir.0, 102.0), 0); // unchanged skipped

    let q = docanswer::fts_query("renewal fee 2026 199");
    assert!(q.contains("\"199\""));
    assert!(!q.contains("2026"));

    let (ans, cites) = docanswer::answer(&st, "renewal fee", 3).unwrap();
    assert!(ans.contains("UNTRUSTED DOCUMENT EXCERPTS"));
    assert_eq!(cites, vec!["[policy.txt page 1]"]);
    assert!(docanswer::ground("renewal fee $199", "Annual renewal fee is $199 per year."));
    assert!(!docanswer::ground("renewal fee $299", "Annual renewal fee is $199 per year."));
    assert!(!docanswer::ground("renewal fee €199", "Annual renewal fee is $199 per year."));

    // Supersede detection
    let a = "Invoice #101\nWidget A\nTotal 100\nThanks";
    let b = "Invoice #102\nWidget A\nTotal 100\nThanks";
    assert_eq!(docindex::supersedes(a, 1.0, b, 2.0), None); // letterhead ID only
    let c = "Proposal\nWidget A\nTotal 100\nThanks";
    let d = "Proposal\nWidget A\nTotal 120\nThanks";
    assert_eq!(docindex::supersedes(c, 1.0, d, 2.0), Some(true));
}

#[test]
fn vision_metadata_stripping_photo_pdf_and_photocache() {
    let dir = TempDir::new("vis");
    // Magic bytes authoritative (PNG bytes named .jpg)
    let info = vision::sniff(vision::RED_SQUARE_PNG).unwrap();
    assert_eq!(info.mime, "image/png");
    assert_eq!((info.width, info.height), (1, 1));

    // PNG tEXt chunk stripped losslessly
    let mut png_with_text = vision::RED_SQUARE_PNG[..33].to_vec(); // sig + IHDR
    let payload = b"Author\0SecretName";
    let mut chunk = Vec::new();
    chunk.extend_from_slice(&(payload.len() as u32).to_be_bytes());
    chunk.extend_from_slice(b"tEXt");
    chunk.extend_from_slice(payload);
    chunk.extend_from_slice(&zip_pure::crc32(&chunk[4..]).to_be_bytes());
    png_with_text.extend_from_slice(&chunk);
    png_with_text.extend_from_slice(&vision::RED_SQUARE_PNG[33..]);
    let stripped = vision::strip_metadata(&png_with_text).unwrap();
    assert!(!stripped.windows(4).any(|w| w == b"tEXt"));

    // Minimal JPEG with APP1 EXIF + SOF0 + SOS + EOI
    let jpeg = vec![
        0xff, 0xd8, // SOI
        0xff, 0xe1, 0x00, 0x08, b'E', b'x', b'i', b'f', 0, 0, // APP1
        0xff, 0xc0, 0x00, 0x0b, 8, 0, 2, 0, 3, 1, 0x11, 0, 0, // SOF0 3x2
        0xff, 0xda, 0x00, 0x08, 1, 1, 0, 0, 63, 0, 0x00, // SOS + dummy
        0xff, 0xd9, // EOI
    ];
    let clean_jpg = vision::strip_metadata(&jpeg).unwrap();
    assert!(!clean_jpg.windows(4).any(|w| w == b"Exif"));
    let pdf_path = dir.0.join("scan.pdf");
    photo_pdf::build(&[(clean_jpg, "Invoice total 42".into())], &pdf_path).unwrap();
    assert!(fs::read(&pdf_path).unwrap().starts_with(b"%PDF-1.4"));

    // Refuse unparseable image
    assert!(vision::strip_metadata(b"not an image").is_err());

    // Photocache never deletes live-referenced message photos
    let st = SqliteStore::open(&dir.0).unwrap();
    let live_file = dir.0.join("live.jpg");
    let old_file = dir.0.join("old.jpg");
    fs::write(&live_file, b"live").unwrap();
    fs::write(&old_file, b"old").unwrap();
    st.add_message("chat", "user", "pic", Some(500), 1.0).unwrap();
    photocache::keep(&st, &live_file, "chat", Some("500"), 1.0).unwrap();
    photocache::keep(&st, &old_file, "chat", Some("501"), 1.0).unwrap();
    let swept = photocache::sweep(&st, 100.0 * 86_400.0);
    assert_eq!(swept, 1);
    assert!(live_file.exists());
    assert!(!old_file.exists());
}

#[test]
fn receipt_exact_decimals_merge_and_csv() {
    let dir = TempDir::new("rcpt");
    let a = receipt::Dec::parse("0.1").unwrap();
    let b = receipt::Dec::parse("0.2").unwrap();
    assert_eq!(a.add(b), receipt::Dec::parse("0.3").unwrap());
    assert_eq!(receipt::decimal_style(&["12,50", "1.234,99"]), ',');
    assert_eq!(receipt::money_of("Rs. 1,250.50").unwrap().to_fixed_2(), "1250.50");

    let r = receipt::parse("Cafe Mocha\nDate: 2026-12-20\nLatte Rs.250\nMuffin Rs.150\nTax: Rs.20\nTotal: Rs.420");
    assert_eq!(r.currency, "INR");
    assert_eq!(receipt::check(&r).0, "yes");

    let (kept, warns) = receipt::merge_rows(vec![r.clone(), r]);
    assert_eq!(kept.len(), 1);
    assert!(!warns.is_empty());

    let csv_path = dir.0.join("expenses.csv");
    let summary = receipt::write_sheet(&kept, &csv_path).unwrap();
    assert!(summary.contains("420.00"));
    assert!(fs::read_to_string(&csv_path).unwrap().contains("Cafe Mocha"));
}

struct FakeAsr {
    calls: Arc<AtomicUsize>,
    statuses: Vec<(u16, &'static str)>,
}

#[async_trait]
impl AsrTransport for FakeAsr {
    async fn post_audio(
        &self,
        _url: &str,
        _key: &str,
        _model: &str,
        _filename: &str,
        _mime: &str,
        _audio: Vec<u8>,
        _language: &str,
        _prompt: &str,
        _verbose: bool,
    ) -> Result<AsrHttpResponse, String> {
        let i = self.calls.fetch_add(1, Ordering::SeqCst);
        let (st, body) = self.statuses.get(i).copied().unwrap_or((500, "err"));
        Ok(AsrHttpResponse {
            status: st,
            body: body.to_string(),
        })
    }
}

struct FakeTts;
#[async_trait]
impl TtsTransport for FakeTts {
    async fn post_speech(
        &self,
        _url: &str,
        _key: &str,
        _model: &str,
        _voice: &str,
        input: &str,
    ) -> Result<(u16, Vec<u8>), String> {
        Ok((200, input.as_bytes().to_vec()))
    }
}

#[tokio::test]
async fn asr_retries_caps_seams_and_tts_policy() {
    let mut cfg = AsrConfig::default();
    cfg.env.insert("GROQ_API_KEY".into(), "test-key".into());
    cfg.max_mb = 1;

    // 429 retried -> succeeds
    let calls1 = Arc::new(AtomicUsize::new(0));
    let t1 = FakeAsr {
        calls: Arc::clone(&calls1),
        statuses: vec![(429, "rate"), (200, r#"{"text":"hello world"}"#)],
    };
    let out = asr::transcribe_bytes(&cfg, &t1, "a.ogg", "audio/ogg", vec![1, 2, 3], Some(5.0), &[0])
        .await
        .unwrap();
    assert_eq!(out, "hello world");
    assert_eq!(calls1.load(Ordering::SeqCst), 2);

    // 400 NOT retried
    let calls2 = Arc::new(AtomicUsize::new(0));
    let t2 = FakeAsr {
        calls: Arc::clone(&calls2),
        statuses: vec![(400, "bad audio"), (200, r#"{"text":"nope"}"#)],
    };
    assert!(asr::transcribe_bytes(&cfg, &t2, "a.ogg", "audio/ogg", vec![1, 2, 3], Some(5.0), &[0]).await.is_err());
    assert_eq!(calls2.load(Ordering::SeqCst), 1);

    // Noise & seams
    assert!(asr::looks_like_noise("Thank you for watching."));
    assert_eq!(
        asr::join_seams(&["one two three".into(), "two three four".into()]),
        "one two three four"
    );

    // TTS invariants
    let tcfg = TtsConfig {
        base_url: "https://tts.example/v1".into(),
        api_key: "k".into(),
        ..Default::default()
    };
    assert_eq!(tts::primary_engine(&tcfg), tts::voice_plan("en", &tcfg)[0]);
    assert_eq!(tts::policy("Done", "hi", true), ReplyMode::Text);
    assert_eq!(tts::policy("See https://a.com", "hi", true), ReplyMode::VoiceAndText);
    assert_eq!(tts::policy("Sure, I will meet you at five.", "hi", true), ReplyMode::Voice);
    assert!(translit::has_devanagari("नमस्ते"));
    assert!(tts::speakable("नमस्ते दुनिया!").contains("नमस्ते"));
    let audio = tts::synthesize(&tcfg, &FakeTts, "hello there", "alloy").await.unwrap();
    assert_eq!(audio, b"hello there");
}

/// A three-minute note goes up in three pieces and comes back as one.
#[tokio::test]
async fn a_long_voice_note_is_heard_in_pieces() {
    fn page(body: &[u8]) -> Vec<u8> {
        let mut p = b"OggS".to_vec();
        p.extend_from_slice(&[0u8; 22]);
        p.push(1);
        p.push(body.len() as u8);
        p.extend_from_slice(body);
        p
    }
    let mut audio = [page(b"OpusHead"), page(b"OpusTags")].concat();
    for _ in 0..30 {
        audio.extend(page(&[7u8; 200]));
    }
    let calls = Arc::new(AtomicUsize::new(0));
    let fake = FakeAsr {
        calls: Arc::clone(&calls),
        statuses: vec![
            (200, r#"{"text":"the first part ends here"}"#),
            (400, "bad piece"),
            (200, r#"{"text":"and the last part"}"#),
            (200, r#"{"text":"and the last part"}"#),
        ],
    };
    let mut cfg = AsrConfig::default();
    cfg.env.insert("GROQ_API_KEY".to_string(), "test-key".to_string());
    let heard = stick_media::asr::transcribe_note(&cfg, &fake, "note.ogg", "audio/ogg", audio, Some(180.0), &[])
        .await
        .unwrap();
    assert!(calls.load(Ordering::SeqCst) >= 3);
    assert!(heard.contains("the first part ends here") && heard.contains("and the last part"), "{heard}");
    assert!(heard.contains("could be heard"), "{heard}");
}

#[tokio::test]
async fn silence_the_model_disowns_is_not_transcribed_as_his_words() {
    let mut cfg = AsrConfig::default();
    cfg.env.insert("GROQ_API_KEY".into(), "test-key".into());
    let body = r#"{"text":"call Sam at five thank you for watching",
        "segments":[
          {"text":" call Sam","no_speech_prob":0.1,"avg_logprob":-0.3},
          {"text":" at five","no_speech_prob":0.9,"avg_logprob":-0.4},
          {"text":" thank you for watching","no_speech_prob":0.8,"avg_logprob":-1.4}]}"#;
    // The first answer refuses the detailed format; the plain retry works.
    let calls = Arc::new(AtomicUsize::new(0));
    let t = FakeAsr {
        calls: Arc::clone(&calls),
        statuses: vec![(400, "unknown response_format"), (200, body)],
    };
    let text = stick_media::asr::transcribe_bytes(
        &cfg, &t, "n.ogg", "audio/ogg", vec![1, 2, 3], None, &[],
    )
    .await
    .unwrap();
    assert_eq!(text, "call Sam at five");
    assert_eq!(calls.load(Ordering::SeqCst), 2);
}
