"""读取当前绑定员工身份标识（服务器端，单次只读，输出 ucid/userCode/姓名/岗位）。"""
import base64
import json
import urllib.request

STORE = "/var/lib/crm-connector/credential_store.bin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")

d = json.load(open(STORE))
material = json.loads(base64.b64decode(d["credential_material_b64"]))
puzu = material["puzu_lease_token"]

req = urllib.request.Request(
    "https://wandou.ke.com/api/v1/users/me",
    headers={"User-Agent": UA, "Accept": "application/json",
             "X-Wandou-Client-Id": "wandou-pc",
             "Origin": "https://wandou.ke.com",
             "Referer": "https://wandou.ke.com/chat",
             "Authorization": "Bearer " + puzu})
with urllib.request.urlopen(req, timeout=12) as r:
    body = json.loads(r.read())

data = body["data"]
print(json.dumps({
    "store_employee_principal": d["employee_principal"],
    "wandou_ucid": data.get("ucid"),
    "wandou_userCode": data.get("userCode"),
    "name": data.get("name"),
    "cityName": data.get("cityName"),
    "positionName": data.get("positionName"),
    "match": str(data.get("ucid")) == str(d["employee_principal"]),
}, ensure_ascii=False, indent=2))
