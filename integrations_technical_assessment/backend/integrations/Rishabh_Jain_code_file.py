import json
import secrets
import base64
import hashlib
import asyncio
from fastapi import Request, HTTPException
from fastapi.responses import HTMLResponse
import httpx
from integrations.integration_item import IntegrationItem
from redis_client import add_key_value_redis, get_value_redis, delete_key_redis

CLIENT_ID = '*******************************' #First Create the Developer account in Hubspot and then generate the Secret Key and Id
CLIENT_SECRET = '*******************************' #First Create the Developer account in Hubspot and then generate the Secret Key and Id
REDIRECT_URI = 'http://localhost:8000/integrations/hubspot/oauth2callback'
SCOPE = 'crm.objects.contacts.read crm.objects.companies.read'
TOKEN_URL = 'https://api.hubapi.com/oauth/v1/token'
AUTHORIZE_URL = 'https://app.hubspot.com/oauth/authorize'

async def authorize_hubspot(user_id, org_id):
    state_data = {
        'state': secrets.token_urlsafe(32),
        'user_id': user_id,
        'org_id': org_id
    }
    encoded_state = base64.urlsafe_b64encode(json.dumps(state_data).encode('utf-8')).decode('utf-8')

    code_verifier = secrets.token_urlsafe(32)
    m = hashlib.sha256()
    m.update(code_verifier.encode('utf-8'))
    code_challenge = base64.urlsafe_b64encode(m.digest()).decode('utf-8').replace('=', '')

    auth_url = f'{AUTHORIZE_URL}?client_id={CLIENT_ID}&redirect_uri={REDIRECT_URI}&scope={SCOPE}&state={encoded_state}&code_challenge={code_challenge}&code_challenge_method=S256'

    await asyncio.gather(
        add_key_value_redis(f'hubspot_state:{org_id}:{user_id}', json.dumps(state_data)), 
        add_key_value_redis(f'hubspot_verifier:{org_id}:{user_id}', code_verifier)
    )

    return auth_url

async def oauth2callback_hubspot(request: Request):
    if request.query_params.get('error'):
        raise HTTPException(status_code=400, detail=request.query_params.get('error'))
    
    code = request.query_params.get('code')
    encoded_state = request.query_params.get('state')
    state_data = json.loads(base64.urlsafe_b64decode(encoded_state).decode('utf-8'))

    user_id = state_data.get('user_id')
    org_id = state_data.get('org_id')
    original_state = state_data.get('state')

    saved_state = await get_value_redis(f'hubspot_state:{org_id}:{user_id}')
    code_verifier = await get_value_redis(f'hubspot_verifier:{org_id}:{user_id}')

    if not saved_state or not code_verifier:
        raise HTTPException(status_code=400, detail='Session expired')
    
    saved_state = json.loads(saved_state)
    if original_state != saved_state.get('state'):
        raise HTTPException(status_code=400, detail='State mismatch')

    async with httpx.AsyncClient() as client:
        response = await client.post(
            TOKEN_URL,
            data={
                'grant_type': 'authorization_code',
                'client_id': CLIENT_ID,
                'client_secret': CLIENT_SECRET,
                'redirect_uri': REDIRECT_URI,
                'code': code,
                'code_verifier': code_verifier.decode('utf-8')
            }
        )
    
    if response.status_code != 200:
        raise HTTPException(status_code=400, detail='Token exchange failed')
    
    await asyncio.gather(
        add_key_value_redis(f'hubspot_credentials:{org_id}:{user_id}', response.text),
        delete_key_redis(f'hubspot_state:{org_id}:{user_id}'),
        delete_key_redis(f'hubspot_verifier:{org_id}:{user_id}')
    )

    return HTMLResponse(content="<html><script>window.close();</script></html>")

async def get_hubspot_credentials(user_id, org_id):
    credentials = await get_value_redis(f'hubspot_credentials:{org_id}:{user_id}')
    if not credentials:
        raise HTTPException(status_code=400, detail='No credentials found')
    
    await delete_key_redis(f'hubspot_credentials:{org_id}:{user_id}')
    return json.loads(credentials)

async def get_items_hubspot(credentials) -> list[IntegrationItem]:
    credentials = json.loads(credentials)
    access_token = credentials.get('access_token')
    if not access_token:
        return []
    
    headers = {
        'Authorization': f'Bearer {access_token}',
        'Content-Type': 'application/json'
    }
    items = []
    
    async with httpx.AsyncClient() as client:
        contacts_res = await client.get(
            'https://api.hubapi.com/crm/v3/objects/contacts',
            headers=headers,
            params={'limit': 100}
        )
        if contacts_res.status_code == 200:
            for contact in contacts_res.json().get('results', []):
                items.append(IntegrationItem(
                    id=contact['id'],
                    name=contact['properties'].get('email', 'No Email'),
                    type='Contact',
                    creation_time=contact['createdAt'],
                    last_modified_time=contact['updatedAt']
                ))
    
   
    async with httpx.AsyncClient() as client:
        companies_res = await client.get(
            'https://api.hubapi.com/crm/v3/objects/companies',
            headers=headers,
            params={'limit': 100}
        )
        if companies_res.status_code == 200:
            for company in companies_res.json().get('results', []):
                items.append(IntegrationItem(
                    id=company['id'],
                    name=company['properties'].get('name', 'Unnamed Company'),
                    type='Company',
                    creation_time=company['createdAt'],
                    last_modified_time=company['updatedAt']
                ))
    
    print(f"Retrieved {len(items)} HubSpot items")
    for item in items:
        print(f"- {item.type}: {item.name} (ID: {item.id})")
    return items