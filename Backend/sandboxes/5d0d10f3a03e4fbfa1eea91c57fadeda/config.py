import numpy as np
from model import Transformer

# HUMAN-IN-THE-LOOP:
hyperparameters = {'num_heads': 8, 'num_layers': 6}
model = Transformer(**hyperparameters)