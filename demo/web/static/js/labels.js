// Turkish names for the values that Core returns. A value that is not listed is shown as it is.

export const ACCEPT = {
  curator_passkey: { label: "Küratör, geçiş anahtarıyla", tone: "ok", note: "Küratör kendi cihazında imzaladı; kişi kanıtlandı." },
  operator_cli: { label: "Operatör, komut satırıyla", tone: "info", note: "Yetkili kişi beyan edildi; geçiş anahtarıyla kanıtlanmadı." },
  consumer_attested: { label: "Gönderenin imzalı beyanı + kullanım politikası", tone: "info", note: "Küratörün kalıcı politikası, göndericinin imzalı beyanıyla yayınladı." },
  policy: { label: "Politika (kimse onaylamadı)", tone: "warn", note: "Gözetimsiz politika yayınladı; bir insan kabul etmedi." },
  none: { label: "Kabul kaydı yok", tone: "warn", note: "Bu sürümü kimin kabul ettiği kayıtlı değil." },
};

export const ORIGIN = {
  human: { label: "İnsan yazdı", tone: "ok" },
  assisted: { label: "Model yardımıyla yazıldı, insan inceledi", tone: "info" },
  model: { label: "Model yazdı", tone: "agent" },
  tool: { label: "Araç üretti", tone: "info" },
  unknown: { label: "Kaynağı bilinmiyor (model gibi işlenir)", tone: "warn" },
};

export const STANDING = {
  approved: { label: "Kabul edildi", tone: "ok" },
  pending: { label: "Beklemede", tone: "warn" },
  rejected: { label: "Reddedildi", tone: "bad" },
  retired: { label: "Emekliye ayrıldı", tone: "" },
};

export const NOTE_KIND = {
  finding: "Bulgu", decision_proposal: "Karar önerisi", dead_end: "Çıkmaz yol",
  convention: "Kural", lesson: "Ders", test_result: "Test sonucu",
};

export const BASIS = {
  kvkk_m7: "KVKK m.7", gdpr_17: "GDPR m.17", court_order: "Mahkeme kararı", contract: "Sözleşme", other: "Diğer",
};

export const CHANNEL = { ingest: "Yerel yükleme", import: "İmzalı paket" };

export const PACKAGE_STATUS = { verified: "Doğrulandı, karar bekliyor", rejected: "Reddedildi", published: "Yayınlandı" };

export const PERSONA = {
  ayse: { name: "Ayşe Yılmaz", short: "Ayşe (İK)", role: "İK uzmanı", principal: "user:ayse.yilmaz" },
  misafir: { name: "Misafir", short: "Misafir", role: "yalnızca herkese açık tanıtım kitabını okur", principal: "user:misafir" },
  asistan: { name: "Demo asistan", short: "Asistan", role: "Ayşe adına çalışan ajan", principal: "agent:demo-asistan" },
  kurator: { name: "Demo küratör", short: "Küratör", role: "kitapların küratörü", principal: "user:demo.kurator" },
};

export const PERSONAL_DATA = { yes: "Var", no: "Yok", unknown: "Belirtilmemiş" };

export function pick(table, key, fallback) {
  return table[key] ?? { label: fallback ?? String(key ?? "—"), tone: "" };
}
