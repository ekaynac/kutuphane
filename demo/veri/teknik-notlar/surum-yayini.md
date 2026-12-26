# Runbook: Sürüm yayını

Sürüm yayınları salı ve perşembe günleri 14:00'te yapılır. Cuma günü ve resmî tatil öncesinde yayın yapılmaz.

## Yayın öncesi

- Tüm testler yeşil olmalıdır.
- Veritabanı değişikliği varsa geri dönüş adımı yazılı olmalıdır.
- Nöbetçi mühendis yayından 30 dakika önce bilgilendirilir.

## Yayın

Yayın iki aşamada yapılır: önce yüzde 10 kullanıcıya, 30 dakika sonra hata oranı yükselmediyse herkese açılır. Hata oranı iki katına çıkarsa yayın hemen geri alınır.

## Yayın sonrası

Yayın notu olay kanalına yazılır. Geri alınan yayınlar için ertesi gün kısa bir inceleme yapılır.
