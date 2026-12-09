# Apify Actor image with Python 3.12 preinstalled
FROM apify/actor-python:3.12

# Install dependencies first so Docker can cache this layer
COPY --chown=myuser:myuser requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy the rest of the Actor source
COPY --chown=myuser:myuser . ./

# Run the Actor
CMD ["python", "-m", "src.main"]
