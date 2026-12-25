# Runbook: Yedekten dönüş

Veritabanı yedeği her gece 02:00'de alınır ve otuz gün saklanır.

## Ne zaman?

Yalnızca veri bozulması veya yanlışlıkla silme durumunda yedekten dönülür. Performans sorunu yedekten dönüş sebebi değildir.

## Adımlar

1. Olay kanalında dönüşü duyurun ve yazma işlemlerini durdurun.
2. Dönülecek yedeği seçin. Seçilen yedeğin tarihi, bozulmadan önceki son temiz zamandan eski olmalıdır.
3. Yedeği ayrı bir ortama geri yükleyin ve kayıt sayılarını kontrol edin.
4. Kontrol başarılıysa üretim veritabanını yeniden adlandırın, geri yüklenen veritabanını yerine koyun.
5. Yazma işlemlerini açın ve olay kanalında bitişi duyurun.

## Dikkat

Yedeğin alındığı andan sonraki işlemler kaybolur. Bu işlemler sevkiyat günlüğünden yeniden oynatılır.
