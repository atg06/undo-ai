# undo-ai (Türkçe)

**Yapay zekâ ajanları için Ctrl+Z.** Herhangi bir yapay zekânın dosyalarında neyi değiştirdiğini gösterir ve tek komutla geri alır. Kod, Excel, Word, PowerPoint ve Jupyter dosyalarıyla çalışır.

```bash
pip install undo-ai
cd projem
undo-ai init                     # ilk kayıt noktası
# ... yapay zekâ çalışır ...
undo-ai status                   # ne değişti (Excel'de hücre hücre)
undo-ai diff                     # tüm farklar
undo-ai report --open            # görsel HTML inceleme sayfası
undo-ai undo                     # hepsini geri al
undo-ai redo                     # vazgeçtim, geri getir
```

## Otomatik kayıt noktaları

| Kullandığın | Komut |
|---|---|
| Claude Code | `undo-ai hooks install claude` (her istekten önce ve her turdan sonra kayıt) |
| Cursor | `undo-ai hooks install cursor` |
| CLI ajanlar (Codex, Aider, Gemini CLI...) | `undo-ai run -- codex "testleri düzelt"` |
| Diğer her şey | `undo-ai watch` (dosyalar durulunca otomatik kayıt) |

## 1.1'de neler yeni

- **Web arayüzü** (`undo-ai ui`): kayıtları ve farkları yalnızca 127.0.0.1'de çalışan yerel bir sayfada gösterir. Her çalıştırmada yeni bir token kullanır.
- **MCP sunucusu** (`undo-ai mcp`): ajanlar altı araçla kayıt alabilir, durumu görebilir ve geri yükleyebilir. Geri yüklemeler onaylanana kadar kuru çalışır.
- **Satır bazında geri alma** (`undo-ai undo-hunks`): tek bir metin dosyasında yalnızca seçilen değişiklik bloklarını geri alır.
- **Geçmişte arama**: `undo-ai timeline DOSYA` bir dosyanın kayıtlar arasındaki değişimini, `undo-ai grep ARAMA` ise bir satırın ne zaman eklenip silindiğini gösterir.
- **Dışa aktarma ve uygulama**: `undo-ai export` değişiklikleri git uyumlu bir yama dosyasına yazar, `undo-ai apply` yamayı ya hep ya hiç uygular ve geri alınabilir.
- **Yeni biçimler**: OpenDocument (`.odt`, `.ods`, `.odp`), CSV/TSV, JSON ve görseller (PNG, JPEG, GIF, WebP, BMP).
- **Daha fazla ajan**: Gemini CLI ve Codex için kancalar; Claude Code, Cursor, Gemini CLI, Codex ve Kiro için MCP ayarı.
- **Tek dosya**: GitHub Release sayfasındaki `undo-ai.pyz` Python 3.9 ve üstünde çalışır.

Ayrıntılar için [İngilizce belgeler](docs/usage.md).

## Neden farklı?

- Ajandan bağımsızdır: aracın düzenlemelerini değil klasörün kendisini kaydeder. Shell komutlarıyla yapılan değişiklikleri de yakalar.
- Excel'de hangi hücrenin değiştiğini (`Bütçe!B1: 1200 -> 1350`), Word'de hangi paragrafın, PowerPoint'te hangi slaytın değiştiğini gösterir.
- Git gerektirmez. Tez, muhasebe ya da tasarım klasörü fark etmez.
- Geri alma işlemi de geri alınabilir: her `undo` öncesi güvenlik kaydı alınır.
- Hiçbir bağımlılığı yoktur. Windows, macOS ve Linux'ta çalışır. İnternete hiçbir şey göndermez.

## Güvenlik

Her `undo` öncesinde mevcut durum otomatik olarak kaydedilir, yani geri alma da geri alınabilir. Ignore edilen ve büyük dosyalara hiç dokunulmaz. Sembolik bağlantı ve junction üzerinden yazma yapılmaz. Redo çok seviyelidir: art arda yapılan birden fazla undo sırayla geri alınabilir. Proje yayınlanmadan önce iki tur bağımsız ajanla test edildi.

Ayrıntılar için [İngilizce README](README.md).
