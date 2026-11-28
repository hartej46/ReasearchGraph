import torch
import torch.nn as nn
from config import model, hyperparameters

# HUMAN-IN-THE-LOOP:
device = torch.device('cpu')
model.to(device)

# Evaluate the model
output = model(torch.randn(1, 1, 512))

print('Model Evaluation Result:', output)