"""Original geometric pictograms, drawn locally without assets or network calls."""
import math

ICON_NAMES = ("siren", "warning", "roads", "transport", "police", "fire",
              "weather", "events", "city", "health", "schools", "utilities", "fuel", "sport", "shops")
TOPIC_ICONS = {key: key for key in ICON_NAMES[2:]}
TOPIC_ICONS.update({"community": "city", "waste": "utilities", "district": "city"})


def icon_for(topic, importance):
    if topic == "alerts":
        return "siren" if importance == "urgent" else "warning"
    if topic in TOPIC_ICONS:
        return TOPIC_ICONS[topic]
    return "siren" if importance == "urgent" else "warning" if importance == "major" else "city"


def draw_icon(draw, name, x, y, size, color):
    """Draw within a 100x100 coordinate square scaled into the reserved column."""
    s = size / 100
    def p(a, b):
        return (round(x + a*s), round(y + b*s))
    w = max(2, round(3.7*s))
    def line(*points):
        draw.line([p(*pt) for pt in points], fill=color, width=w, joint="curve")
    def rect(a,b,c,d, radius=0):
        box = (*p(a,b), *p(c,d))
        if radius:
            draw.rounded_rectangle(box, radius=round(radius*s), outline=color, width=w)
        else:
            draw.rectangle(box, outline=color, width=w)
    def ellipse(a,b,c,d):
        draw.ellipse((*p(a,b), *p(c,d)), outline=color, width=w)
    def dot(a,b,r=2.5):
        draw.ellipse((*p(a-r,b-r), *p(a+r,b+r)), fill=color)
    def poly(*points):
        line(*points,points[0])
    def arc(a,b,c,d,start,end):
        draw.arc((*p(a,b),*p(c,d)), start=start, end=end, fill=color, width=w)

    if name == "siren":
        arc(28,27,72,76,180,360)
        line((28,51),(28,72),(72,72),(72,51))
        rect(21,72,79,85,3)
        line((50,8),(50,19)); line((16,21),(24,30)); line((84,21),(76,30))
        line((6,49),(18,49)); line((82,49),(94,49))
        line((50,40),(50,58)); dot(50,65)
    elif name == "warning":
        poly((50,12),(90,84),(10,84))
        line((50,36),(50,61)); dot(50,73)
    elif name == "roads":
        rect(9,29,91,60,4)
        for i in (15,35,55,75):
            line((i,58),(i+14,31))
        line((24,60),(18,84)); line((76,60),(82,84))
        line((50,9),(50,22)); line((8,14),(17,22)); line((92,14),(83,22))
    elif name == "transport":
        rect(20,12,80,79,10); rect(28,24,72,49,3)
        line((20,59),(80,59)); line((35,18),(65,18))
        dot(32,69,4); dot(68,69,4)
        rect(25,79,36,90,3); rect(64,79,75,90,3)
        line((11,31),(20,31)); line((80,31),(89,31))
    elif name == "police":
        poly((50,10),(84,24),(80,57),(68,75),(50,90),(32,75),(20,57),(16,24))
        star=[]
        for i in range(10):
            ang=-math.pi/2+i*math.pi/5
            r=20 if i%2==0 else 8
            star.append((50+r*math.cos(ang),47+r*math.sin(ang)))
        poly(*star)
    elif name == "fire":
        poly((53,8),(64,28),(62,42),(74,34),(85,58),(81,75),(68,88),(50,92),(31,86),(18,72),(17,55),(28,37),(34,48),(42,28))
        poly((52,48),(63,67),(60,81),(50,87),(40,81),(36,71))
    elif name == "weather":
        ellipse(55,12,79,36)
        for angle in (0,45,90,180,225,270,315):
            a=math.radians(angle)
            line((67+16*math.cos(a),24+16*math.sin(a)),(67+22*math.cos(a),24+22*math.sin(a)))
        arc(11,47,45,81,90,260); arc(30,34,73,78,180,320)
        arc(62,51,90,81,270,90); line((28,81),(76,81))
    elif name == "events":
        rect(12,21,88,87,7); line((12,41),(88,41))
        line((31,12),(31,29)); line((69,12),(69,29))
        for a,b in ((31,54),(50,54),(69,54),(31,70),(50,70),(69,70)):
            dot(a,b,3)
    elif name == "city":
        rect(14,37,43,86); rect(43,15,85,86)
        line((8,86),(92,86))
        for a,b in ((24,49),(24,63),(55,29),(70,29),(55,44),(70,44),(55,59),(70,59)):
            rect(a,b,a+5,b+6)
        rect(58,72,70,86)
    elif name == "health":
        poly((50,89),(15,52),(10,34),(15,20),(29,13),(43,18),(50,29),(57,18),(71,13),(85,20),(90,34),(85,52))
        line((17,49),(37,49),(44,35),(54,65),(62,49),(83,49))
    elif name == "schools":
        poly((5,36),(50,14),(95,36),(50,58))
        line((24,45),(24,66),(50,82),(76,66),(76,45))
        line((95,36),(95,66)); dot(95,72,3)
    elif name == "utilities":
        poly((55,8),(23,55),(46,55),(42,91),(79,42),(55,42))
    elif name == "fuel":
        # Заправочная колонка со шлангом.
        rect(16,12,60,90,6); rect(24,22,52,42,3)
        line((10,90),(66,90))
        line((60,34),(74,34),(82,44),(82,74))
        line((82,74),(76,80)); rect(78,24,88,36,2)
    elif name == "sport":
        # Ракетка (с отверстиями, как у падела) и мяч со швом.
        ellipse(10,10,62,62)
        for a, b in ((28,26),(44,26),(22,38),(36,38),(50,38),(28,50),(44,50)):
            dot(a, b, 2.6)
        line((53,55),(80,84)); line((57,51),(84,80)); line((80,84),(84,80))
        ellipse(66,10,92,36)
        arc(56,14,78,34,-50,50)
    elif name == "shops":
        # Пакет с ручками.
        poly((18,36),(82,36),(88,90),(12,90))
        arc(34,14,66,50,180,360)
        dot(34,46,3); dot(66,46,3)
    else:
        raise ValueError("Unknown pictogram")
