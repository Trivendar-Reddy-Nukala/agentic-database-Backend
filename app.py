from flask import Flask, request, jsonify
from flask_cors import CORS
from pymongo import MongoClient
import google.generativeai as genai
import os
import json
from bson import json_util

app = Flask(__name__)
CORS(app)

# Configure Gemini API
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', 'your-gemini-api-key-here')
genai.configure(api_key=GEMINI_API_KEY)

# Store active connections
active_connections = {}

@app.route('/api/connect', methods=['POST'])
def connect_mongodb():
    """Connect to MongoDB and retrieve database schema"""
    try:
        data = request.json
        connection_url = data.get('connection_url')
        
        if not connection_url:
            return jsonify({'error': 'Connection URL is required'}), 400
        
        # Create MongoDB client
        client = MongoClient(connection_url, serverSelectionTimeoutMS=5000)
        
        # Test connection
        client.server_info()
        
        # Get list of databases
        databases = client.list_database_names()
        
        # Get schema information for context
        schema_info = {}
        for db_name in databases:
            if db_name not in ['admin', 'local', 'config']:
                db = client[db_name]
                collections = db.list_collection_names()
                schema_info[db_name] = {}
                
                for coll_name in collections[:10]:  # Limit to 10 collections per DB
                    # Get sample document to understand schema
                    sample = db[coll_name].find_one()
                    if sample:
                        schema_info[db_name][coll_name] = list(sample.keys())
        
        # Store connection
        connection_id = str(hash(connection_url))
        active_connections[connection_id] = {
            'client': client,
            'schema': schema_info
        }
        
        return jsonify({
            'success': True,
            'connection_id': connection_id,
            'databases': databases,
            'schema': schema_info
        })
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/query', methods=['POST'])
def process_query():
    """Process natural language query using Gemini and execute on MongoDB"""
    try:
        data = request.json
        connection_id = data.get('connection_id')
        user_prompt = data.get('prompt')
        
        if not connection_id or connection_id not in active_connections:
            return jsonify({'error': 'Invalid connection'}), 400
        
        if not user_prompt:
            return jsonify({'error': 'Prompt is required'}), 400
        
        connection = active_connections[connection_id]
        client = connection['client']
        schema = connection['schema']
        
        # Generate MongoDB query using Gemini
        model = genai.GenerativeModel('gemini-2.0-flash-lite')
        
        prompt = f"""
You are a MongoDB query expert. Given the following MongoDB schema and a user request, generate a valid MongoDB query.

Database Schema:
{json.dumps(schema, indent=2)}

User Request: {user_prompt}

Generate ONLY a valid MongoDB query in the following JSON format:
{{
  "database": "database_name",
  "collection": "collection_name",
  "operation": "find" or "aggregate" or "count",
  "query": {{}},
  "projection": {{}},
  "sort": {{}},
  "limit": 10,
  "pipeline": [] (only for aggregate operations)
}}

Rules:
1. Use only databases and collections that exist in the schema
2. For date queries, use MongoDB date operators like $gte, $lte
3. For aggregate operations, provide the pipeline array
4. Always include a reasonable limit (default 10, max 100)
5. Return ONLY the JSON object, no explanations

Example for "top 5 selling products":
{{
  "database": "sales_db",
  "collection": "products",
  "operation": "aggregate",
  "pipeline": [
    {{"$group": {{"_id": "$product_name", "total_sales": {{"$sum": "$quantity"}}}}}},
    {{"$sort": {{"total_sales": -1}}}},
    {{"$limit": 5}}
  ]
}}
"""
        
        response = model.generate_content(prompt)
        generated_query = response.text
        
        # Extract JSON from response
        generated_query = generated_query.strip()
        if generated_query.startswith('```json'):
            generated_query = generated_query[7:]
        if generated_query.startswith('```'):
            generated_query = generated_query[3:]
        if generated_query.endswith('```'):
            generated_query = generated_query[:-3]
        
        query_obj = json.loads(generated_query.strip())
        
        # Execute query
        db = client[query_obj['database']]
        collection = db[query_obj['collection']]
        
        results = []
        if query_obj['operation'] == 'aggregate':
            cursor = collection.aggregate(query_obj.get('pipeline', []))
            results = list(cursor)
        elif query_obj['operation'] == 'count':
            count = collection.count_documents(query_obj.get('query', {}))
            results = [{'count': count}]
        else:  # find
            cursor = collection.find(
                query_obj.get('query', {}),
                query_obj.get('projection', {})
            )
            if query_obj.get('sort'):
                cursor = cursor.sort(list(query_obj['sort'].items()))
            if query_obj.get('limit'):
                cursor = cursor.limit(query_obj['limit'])
            results = list(cursor)
        
        # Convert BSON to JSON
        results_json = json.loads(json_util.dumps(results))
        
        return jsonify({
            'success': True,
            'generated_query': query_obj,
            'results': results_json,
            'count': len(results_json)
        })
        
    except json.JSONDecodeError as e:
        return jsonify({
            'error': 'Failed to parse generated query',
            'details': str(e),
            'raw_response': generated_query
        }), 500
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/disconnect', methods=['POST'])
def disconnect_mongodb():
    """Disconnect from MongoDB"""
    try:
        data = request.json
        connection_id = data.get('connection_id')
        
        if connection_id and connection_id in active_connections:
            active_connections[connection_id]['client'].close()
            del active_connections[connection_id]
        
        return jsonify({'success': True})
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

if __name__ == '__main__':
    app.run(debug=True, port=5000)