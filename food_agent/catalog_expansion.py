"""Additive, replayable reference foods/recipes; never overwrite submitted facts."""
from .food_database import CORE, NUTRIENTS
from .recipe_discovery import FoodIdentity, dynamic_food


def merge_expansion(ingredients, recipes, prices, evidence, extension):
    """Accept generated references with explicit methods, not invented citations."""
    for row in extension.get('ingredients', []):
        if row['id'] in ingredients:
            continue
        clean = dict(row)
        if clean.get('category') == '水产' and any(x in clean['name'] for x in ('鱿鱼','墨鱼','章鱼','八爪鱼')):
            clean['allergens'] = sorted((set(clean.get('allergens',[])) - {'鱼类','头足类'}) | {'海鲜','软体动物'})
        ingredients[row['id']] = clean
    priced = {r['ingredient_id'] for r in prices}
    for row in extension.get('prices', []):
        if row['ingredient_id'] not in ingredients or row['ingredient_id'] in priced:
            continue
        prices.append(dict(row))
        priced.add(row['ingredient_id'])
    ids, names = {r['id'] for r in recipes}, {r['name'] for r in recipes}
    for row in extension.get('recipes', []):
        if row['id'] in ids or row['name'] in names:
            continue
        recipes.append(dict(row))
        ids.add(row['id'])
        names.add(row['name'])
    from .food_enrichment import Supplement
    price_map = {r['ingredient_id']: r for r in prices}
    for record in extension.get('supplements', []):
        item = ingredients.get(record['ingredient_id'])
        if not item or not item.get('identity_reviewed'):
            continue
        supplement = Supplement.model_validate(record)
        if item['status'] == 'pending':
            # These are candidate values explicitly excluded by identity review.
            for key in NUTRIENTS:
                item[key] = None
        columns = dict(zip(('kcal','protein_g','carbs_g','fat_g','sodium_mg'),
                          (supplement.kcal,supplement.protein,supplement.carbs,supplement.fat,supplement.sodium_mg)))
        updated = {**item, **{k:v for k,v in columns.items() if item.get(k) is None and v is not None}}
        if sum(updated.get(k) or 0 for k in ('protein_g','carbs_g','fat_g')) > 105:
            raise ValueError('补缺后宏量营养范围错误：'+item['id'])
        updated.update(status='estimated', estimation_method=supplement.basis,
                       nutrition_ready=all(updated.get(k) is not None for k in CORE))
        ingredients[item['id']] = updated
        old_price = price_map.get(item['id'])
        if supplement.price is not None and not (old_price and old_price.get('cost_ready')):
            if old_price:
                prices.remove(old_price)
            new_price = {'ingredient_id':item['id'],'normalized_price':supplement.price,
                'normalized_unit':'kg' if item['unit']=='g' else 'L','cost_ready':True,
                'status':'estimated','source_url':supplement.source_urls[0] if supplement.source_urls else '',
                'source_urls':supplement.source_urls,'estimation_method':supplement.basis,
                'region':'全国经验参考','price_date':None,'date_precision':'unknown'}
            prices.append(new_price)
            price_map[item['id']] = new_price
        evidence.append({'dataset':'ingredients','record_id':item['id'], 'status':'estimated',
            'method':supplement.basis,'source_urls':supplement.source_urls,
            'supplemented_fields':[k for k,v in columns.items() if item.get(k) is None and v is not None],
            'policy':'仅补本地未知，不覆盖原有已知值；错配候选值先清空'})
    patches = {r['id']: r for r in extension.get('recipe_patches', [])}
    for index, old in enumerate(recipes):
        patch = patches.get(old['id'])
        if patch is None:
            continue
        if old['name'] != patch['name']:
            raise ValueError('菜谱修订不能隐式改变原菜名：'+old['id'])
        evidence.append({'dataset':'recipes','record_id':old['id'], 'status':'estimated',
            'method':patch['estimation_method'],'previous_recipe':old,
            'policy':'以明确标记的家常修订配方替换有身份/单位问题的候选；原始提交仍在不可变归档'})
        recipes[index] = dict(patch)
    evidence.extend(extension.get('evidence', []))


def reference_food(identity, supplement, version, source_urls):
    food = dynamic_food(identity, version)
    values = (supplement.kcal, supplement.protein, supplement.carbs, supplement.fat)
    if any(v is None for v in values) or sum(values[1:]) > 105:
        raise ValueError('扩充食材核心估值不完整或宏量营养不合理')
    row = {'id': food.id, 'name': food.name, 'aliases': [], 'category': identity.category,
        'group': food.group, 'state': identity.state, 'unit': identity.unit,
        'edible_basis': '100'+identity.unit+' edible', 'allergens': list(food.allergens),
        'allergen_basis': '模型整理可能过敏原并作规则补充；复合制品按实际配料标签',
        'status': 'estimated', 'identity_reviewed': True, 'nutrition_ready': supplement.sodium_mg is not None,
        'source_url': source_urls[0] if source_urls else '', 'source_urls': source_urls,
        'source_review': 'search_assisted_model_reference' if source_urls else 'model_reference',
        'source_title': '全国普通食品参考估算（非检测值）',
        'estimation_method': supplement.basis, 'identity_review_note': identity.identity_basis,
        **{k: None for k in NUTRIENTS},
        **dict(zip(('kcal', 'protein_g', 'carbs_g', 'fat_g'), values)), 'sodium_mg': supplement.sodium_mg}
    price = None if supplement.price is None else {'ingredient_id': food.id,
        'normalized_price': supplement.price, 'normalized_unit': food.unit, 'cost_ready': True,
        'status': 'estimated', 'source_url': row['source_url'], 'source_urls': source_urls,
        'estimation_method': supplement.basis, 'region': '全国参考，不保证当地报价',
        'date_precision': 'unknown', 'price_date': None, 'price_type': 'model_reference'}
    return row, price
