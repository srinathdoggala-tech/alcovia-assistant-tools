from app.main import app
import json

# Get OpenAPI spec
openapi = app.openapi()
print('OpenAPI version:', openapi.get('openapi'))
print('Title:', openapi.get('info', {}).get('title'))
print('Version:', openapi.get('info', {}).get('version'))
print()

# Check examples in schemas
components = openapi.get('components', {})
schemas = components.get('schemas', {})
print('Schemas with examples:')
for name, schema in schemas.items():
    if 'examples' in schema:
        print('  {}: {} example(s)'.format(name, len(schema['examples'])))
    for prop_name, prop_schema in schema.get('properties', {}).items():
        if 'examples' in prop_schema:
            print('  {}.{}: {} example(s)'.format(name, prop_name, len(prop_schema['examples'])))