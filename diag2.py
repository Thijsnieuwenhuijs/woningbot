import re, bot
from bs4 import BeautifulSoup
o=bot.Ophaler(); s=BeautifulSoup(o.gewoon("https://www.rotsvast.nl/wonen/"),"lxml")
print("@R",[a["href"] for a in s.find_all("a",href=True)][40:75])
