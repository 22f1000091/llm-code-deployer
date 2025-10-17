import os
import json
import base64
import subprocess
import time
import shutil
import threading
from flask import Flask, request, jsonify
from dotenv import load_dotenv
import google.generativeai as genai
import requests

# Load environment variables from .env file
load_dotenv()

# --- Configuration ---
# Your personal secret key to verify incoming requests
MY_SECRET = os.getenv("MY_SECRET")
# Your GitHub username
GITHUB_USER = os.getenv("GITHUB_USER")
# Your Google Gemini API Key
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")
# Your GitHub Personal Access Token (PAT) with 'repo' and 'workflow' scopes
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")

# --- Configuration Validation ---
if not all([MY_SECRET, GITHUB_USER, GOOGLE_API_KEY, GITHUB_TOKEN]):
    raise ValueError("One or more required environment variables are missing from your .env file.")

# Initialize Flask App and configure the Gemini client
app = Flask(__name__)
genai.configure(api_key=GOOGLE_API_KEY)


# --- Helper Functions ---

def run_command(command, working_dir):
    """Executes a shell command with the GitHub Token in its environment."""
    try:
        # Create a copy of the current environment
        env = os.environ.copy()
        # Add the GitHub Token. The GitHub CLI ('gh') automatically uses this.
        env['GH_TOKEN'] = GITHUB_TOKEN

        result = subprocess.run(
            command,
            shell=True,
            check=True,
            capture_output=True,
            text=True,
            cwd=working_dir,
            env=env  # Pass the modified environment to the subprocess
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError as e:
        print(f"Error executing command: {command}")
        print(f"Stdout: {e.stdout}") # Log stdout for more context on errors
        print(f"Stderr: {e.stderr}")
        raise

def get_llm_code(brief, existing_code=None, attachments=None):
    """Generates or revises code using the Gemini API."""
    prompt_content = f"Brief: {brief}\n\n"
    if attachments:
        prompt_content += "Attachments:\n"
        for name, content in attachments.items():
            prompt_content += f"- {name}: '''\n{content}\n'''\n\n"

    if existing_code:
        prompt = (
            "You are an expert web developer. Your task is to revise the provided HTML code based on a new brief. "
            "Only output the complete, final, revised HTML code. Do not add any explanations or markdown formatting like ```html.\n\n"
            f"Existing Code:\n```html\n{existing_code}\n```\n\n"
            f"Revision Instructions:\n{prompt_content}"
        )
    else:
        prompt = (
            "You are an expert web developer. Your task is to create a complete, self-contained, single-file HTML application based on the brief. "
            "The HTML file must include all necessary HTML, CSS, and JavaScript. "
            "Only output the raw HTML code. Do not add any explanations or markdown formatting like ```html.\n\n"
            f"{prompt_content}"
        )

    print("--- Sending prompt to Gemini ---")
    model = genai.GenerativeModel('gemini-2.5-pro')
    response = model.generate_content(prompt)
    print("--- Received response from Gemini ---")
    return response.text.strip()

def enable_github_pages(repo_name: str):
    """Enables GitHub Pages for a repository using the GitHub REST API."""
    url = f"https://api.github.com/repos/{GITHUB_USER}/{repo_name}/pages"
    
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github.v3+json",
    }
    
    payload = {
        "build_type": "legacy",
        "source": {
            "branch": "main",
            "path": "/"
        }
    }

    print(f"Attempting to enable GitHub Pages for {GITHUB_USER}/{repo_name}...")
    try:
        response = requests.post(url, headers=headers, json=payload)
        if response.status_code == 201:
            print(f"✅ Success! GitHub Pages enabled.")
            print(f"   Site will be live at: https://{GITHUB_USER}.github.io/{repo_name}/")
            return response.json()
        else:
            print(f"❌ Error: Failed to enable GitHub Pages.")
            print(f"   Status Code: {response.status_code}")
            print(f"   Response: {response.text}")
            # Raise an exception to be caught by the main handler
            response.raise_for_status()
            
    except requests.exceptions.RequestException as e:
        print(f"❌ An exception occurred during the GitHub Pages API request: {e}")
        raise

def notify_evaluation_server(payload):
    """Sends the result to the evaluation URL with exponential backoff."""
    url = payload.pop("evaluation_url")
    max_retries = 5
    delay = 1

    for attempt in range(max_retries):
        try:
            print(f"Attempt {attempt + 1}: Notifying {url}")
            response = requests.post(url, json=payload, headers={"Content-Type": "application/json"}, timeout=10)
            if response.status_code == 200:
                print("Successfully notified evaluation server.")
                return
            else:
                print(f"Notification failed with status {response.status_code}: {response.text}")
        except requests.RequestException as e:
            print(f"Notification request failed: {e}")

        print(f"Retrying in {delay} seconds...")
        time.sleep(delay)
        delay *= 2

    print("Failed to notify evaluation server after all retries.")

def handle_request(data):
    """The main logic for building/revising the app."""
    task_id = data.get('task', 'default-task')
    repo_name = task_id
    temp_dir = os.path.join(os.getcwd(), "temp", repo_name) # Use a local temp dir for clarity

    try:
        # 1. Prepare Workspace and Attachments
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
        os.makedirs(temp_dir)

        attachments = {}
        for attachment in data.get("attachments", []):
            header, encoded = attachment['url'].split(",", 1)
            # Decode content based on type, assuming utf-8 for text
            if "base64" in header:
                file_content = base64.b64decode(encoded).decode('utf-8', errors='ignore')
            else:
                file_content = encoded # If not base64, assume raw content
            attachments[attachment['name']] = file_content

        # 2. Generate or Revise Code with LLM
        round_num = data['round']
        generated_code = ""
        readme_content = "" # To store README content

        if round_num == 1:
            generated_code = get_llm_code(data['brief'], attachments=attachments)
            readme_content = f"# {repo_name}\n\nThis project was generated automatically using LLMs for Round 1.\n\n## Brief\n\n{data['brief']}\n\n## Setup and Usage\n\nSimply open `index.html` in your web browser. No special setup required."

            print(f"Initializing git repository in {temp_dir}")
            run_command("git init", temp_dir)
            run_command("git branch -M main", temp_dir)
            
            with open(os.path.join(temp_dir, "index.html"), "w", encoding='utf-8') as f:
                f.write(generated_code)
            
            license_text = """MIT License

Copyright (c) 2025 Sameer

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE."""
            with open(os.path.join(temp_dir, "LICENSE"), "w", encoding='utf-8') as f:
                f.write(license_text)
            
            with open(os.path.join(temp_dir, "README.md"), "w", encoding='utf-8') as f:
                f.write(readme_content)

            run_command("git add index.html LICENSE README.md", temp_dir)
            run_command('git commit -m "feat: Initial application generation (Round 1)"', temp_dir)
            
            print(f"Creating GitHub repo '{repo_name}' and pushing initial commit.")
            run_command(f"gh repo create {repo_name} --public --source=. --push", temp_dir)
            
            print("Waiting 5 seconds for branch to be available on GitHub...")
            time.sleep(5)

            # --- MODIFICATION: Use the direct requests-based function ---
            enable_github_pages(repo_name)
            
        elif round_num == 2:
            print(f"Cloning existing repo: {repo_name}")
            run_command(f"gh repo clone {repo_name} .", temp_dir)
            
            existing_code_path = os.path.join(temp_dir, "index.html")
            existing_readme_path = os.path.join(temp_dir, "README.md")
            existing_html_code = ""
            if os.path.exists(existing_code_path):
                with open(existing_code_path, 'r', encoding='utf-8') as f: existing_html_code = f.read()
            
            existing_readme_for_llm = ""
            if os.path.exists(existing_readme_path):
                 with open(existing_readme_path, 'r', encoding='utf-8') as f: existing_readme_for_llm = f.read()

            generated_code = get_llm_code(data['brief'], existing_code=existing_html_code, attachments=attachments)
            readme_content = existing_readme_for_llm + f"\n\n## Round 2 Revision\n\n* **Brief**: {data['brief']}\n* **Date**: {time.strftime('%Y-%m-%d %H:%M:%S IST')}"
            
            with open(os.path.join(temp_dir, "index.html"), "w", encoding='utf-8') as f: f.write(generated_code)
            with open(os.path.join(temp_dir, "README.md"), "w", encoding='utf-8') as f: f.write(readme_content)

            run_command("git add .", temp_dir)
            run_command('git commit -m "feat: Revise application (Round 2)"', temp_dir)
            run_command("git push", temp_dir)

        # 4. Notify Evaluation Server
        commit_sha = run_command("git rev-parse HEAD", temp_dir)
        print("Waiting 20 seconds for GitHub Pages to deploy...")
        time.sleep(20)

        payload = {
            "email": data["email"], "task": task_id, "round": round_num, "nonce": data["nonce"],
            "repo_url": f"https://github.com/{GITHUB_USER}/{repo_name}", "commit_sha": commit_sha,
            "pages_url": f"https://{GITHUB_USER}.github.io/{repo_name}/", "evaluation_url": data["evaluation_url"]
        }
        notify_evaluation_server(payload)

    except Exception as e:
        print(f"An error occurred in the handler thread for task {task_id}: {e}")
    finally:
        # 5. Cleanup
        print(f"Cleaning up temporary directory: {temp_dir}...")
        def remove_readonly(func, path, excinfo):
            """Error handler for shutil.rmtree that handles read-only files on Windows."""
            import stat
            if not os.access(path, os.W_OK):
                os.chmod(path, stat.S_IWUSR)
                func(path)
        
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, onerror=remove_readonly)
        
        print("--- Request handling complete ---")


# --- Flask API Endpoint ---

@app.route('/api-endpoint', methods=['POST'])
def api_endpoint():
    """Receives requests, validates them, and starts a background thread."""
    if not request.is_json:
        return jsonify({"error": "Request must be JSON"}), 400

    data = request.get_json()
    
    if data.get("secret") != MY_SECRET:
        return jsonify({"error": "Invalid secret"}), 401

    print(f"--- Received valid request for task {data.get('task')} round {data.get('round')} ---")

    thread = threading.Thread(target=handle_request, args=(data,))
    thread.start()

    return jsonify({"status": "Request received and is being processed."}), 200


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=8080)

