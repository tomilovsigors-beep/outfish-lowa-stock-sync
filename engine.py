import json, os, re
from pathlib import Path
from supplier import norm_size

ROOT=Path(__file__).resolve().parent
LOWA=os.getenv("LOWA_LOCATION_ID","gid://shopify/Location/107817075026")
VEIKALS=os.getenv("VEIKALS_LOCATION_ID","gid://shopify/Location/84891861330")
LOWA_LT=os.getenv("LOWA_LT_LOCATION_ID","gid://shopify/Location/130436727122")


def load_json(name):
    with open(ROOT/"config"/name, encoding="utf-8") as f: return json.load(f)

def load_locked_map():
    """Base locked map plus optional additions in locked_inventory_map_extra.json."""
    locked=load_json("locked_inventory_map.json")
    if (ROOT/"config"/"locked_inventory_map_extra.json").exists():
        for k,v in load_json("locked_inventory_map_extra.json").items():
            if k in locked and locked[k]!=v:
                raise ValueError(f"conflicting locked entry: {k}")
            locked[k]=v
    return locked

def is_skip(model,color,width,rules):
    for r in rules:
        if (r["model"] in ("*",model) and r["color"] in ("*",color) and r["width"] in ("*",width)):
            return r["reason"]
    return None

def variant_size(v):
    # Exact numeric extraction only; no fuzzy product/title matching.
    vals=[o["value"] for o in v.get("selectedOptions",[])]+[v.get("title","")]
    for val in vals:
        s=norm_size(val)
        if s: return s
    return None

def qmap(level):
    return {q["name"]: q["quantity"] for q in level.get("quantities",[])}

def make_dry_run(supplier_rows, shopify):
    product_map=load_json("product_map.json"); rules=load_json("skip_rules.json")
    results=[]
    for row in supplier_rows:
        model,color,width=row["model"],row["color"],row["width"]
        reason=is_skip(model,color,width,rules)
        key=f"{model}|{color}|{width}"
        if reason:
            results.append({**row,"action":"skip_by_rule","reason":reason}); continue
        pid=product_map.get(key)
        if not pid:
            # Zero-only unresolved rows are harmless but still visible in log.
            results.append({**row,"action":"unmapped_product","reason":key}); continue
        p=shopify.product_inventory(pid)
        variants={variant_size(v):v for v in p["variants"]["nodes"] if variant_size(v)}
        for warehouse, location_id, stock_key in (("lv", LOWA, "stock"), ("lt", LOWA_LT, "stock_lt")):
            for size,target in row.get(stock_key, {}).items():
                v=variants.get(size)
                if not v:
                    if target != 0:
                        results.append({"model":model,"color":color,"width":width,"size":size,"warehouse":warehouse,"target":target,"action":"skip_missing_variant","productId":pid})
                    continue
                levels=v["inventoryItem"]["inventoryLevels"]["nodes"]
                byloc={x["location"]["id"]:x for x in levels}
                level=byloc.get(location_id); store=byloc.get(VEIKALS)
                store_on=qmap(store).get("on_hand",0) if store else 0
                base={"model":model,"color":color,"width":width,"size":size,"warehouse":warehouse,"locationId":location_id,"target":target,"productId":pid,"variantId":v["id"],"inventoryItemId":v["inventoryItem"]["id"],"storeOnHand":store_on}
                if level is None:
                    if target<=0:
                        continue
                    if warehouse=="lt":
                        # The Lithuanian location is new: its inventory level is created
                        # during /sync, but only for reviewed (locked) inventory items.
                        results.append({**base,"action":"update","needsActivation":True,"lowaOnHand":0,"lowaAvailable":0,"committed":0})
                    elif store_on<=0:
                        results.append({**base,"action":"skip_lowa_inactive"})
                    continue
                qm=qmap(level); current=qm.get("on_hand",0); committed=qm.get("committed",0); available=qm.get("available",0)
                # Store priority: do not create/activate LOWA solely because store has stock. Existing LOWA levels may still be reconciled.
                action="update" if current != target else "no_change"
                results.append({**base,"action":action,"needsActivation":False,"lowaOnHand":current,"lowaAvailable":available,"committed":committed})
    return results

def build_sync_batch(dry_rows):
    locked=load_locked_map()
    batch=[]; rejected=[]
    for r in dry_rows:
        if r.get("action")!="update": continue
        lock_key=f'{r["productId"]}|{r["size"]}'
        locked_item=locked.get(lock_key)
        if not locked_item or locked_item.get("inventoryItemId")!=r.get("inventoryItemId"):
            rejected.append({**r,"action":"blocked_unlocked_mapping"}); continue
        batch.append({"inventoryItemId":r["inventoryItemId"],"locationId":r.get("locationId",LOWA),"quantity":int(r["target"]),"changeFromQuantity":int(r["lowaOnHand"]),"needsActivation":bool(r.get("needsActivation"))})
    return batch,rejected
