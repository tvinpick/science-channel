import json
from bot.ai import Editor
draft = {"id": "c0", "title_de": "Rezeptfälschung in Neuenmarkt – Kripo Bayreuth sucht Zeugen",
 "published": "2026-12-11", "text_de": "NEUENMARKT, LKR. KULMBACH. Ein 43-jähriger Mann versuchte am Donnerstag in einer Apotheke in Neuenmarkt, mit einem gefälschten Rezept ein teures Krebsmedikament zu erhalten. Die Apothekerin schöpfte Verdacht und verständigte die Polizei, die den Mann festnahm. Die Kriminalpolizei Bayreuth sucht Zeugen, denen am Donnerstag zwischen 16 und 18 Uhr ein grauer Opel mit NOH-Kennzeichen am Bahnhof und in der Schützenstraße aufgefallen ist. Hinweise unter 0921/506-0.",
 "title": "Полиция Байройта ищет свидетелей по делу о поддельном рецепте", "place": "Ноймаркт",
 "paragraphs": ["В Ноймаркт-ин-дер-Оберпфальц 43-летний мужчина попытался получить по поддельному рецепту дорогое лекарство от рака. Подозрительного клиента задержала полиция.",
                "Криминальная полиция Байройта просит свидетелей, заметивших 10 декабря с 16:00 до 18:00 подозрительный серый Opel с госномером «NOH» у вокзала и на Schützenstraße, обратиться по телефону 0921/506-0."]}
ed = Editor()
print("models:", ed.describe())
print(json.dumps(ed.verify([draft]), ensure_ascii=False, indent=1))
