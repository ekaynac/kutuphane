# Runbook: Sevkiyat kuyruğu tıkandı

Sevkiyat emirleri kuyruğunda 15 dakikadan uzun bekleyen kayıt varsa kuyruk tıkanmış sayılır.

## Belirti

- Sevkiyat panosunda "bekleyen emir" sayısı artar, azalmaz.
- Depo terminalleri "emir alınamadı" uyarısı verir.

## Kontrol

1. Kuyruk işçisinin son çalışma zamanına bakın. Beş dakikadan eskiyse işçi durmuştur.
2. Hata günlüğünde aynı emir numarasının tekrar tekrar başarısız olup olmadığına bakın.

## Çözüm

Tek bir emir yüzünden tıkanma varsa emri "ölü mektup" kuyruğuna taşıyın ve işçiyi yeniden başlatın. Birden çok emir etkileniyorsa işçiyi yeniden başlatın, sonra nöbetçi mühendise haber verin. İşçiyi yeniden başlatmak bekleyen emirleri kaybettirmez.
