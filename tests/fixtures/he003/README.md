# Fixed photographic input

`astronaut.png` is the NASA astronaut image distributed by scikit-image v0.21.0:
https://raw.githubusercontent.com/scikit-image/scikit-image/v0.21.0/skimage/data/astronaut.png

SHA-256: `88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5`.
It has **no depth ground truth**. Use for neural inference/loading and future native parity only,
never for MAE/RMSE/AbsRel/δ1. Test-generated RGB-D arrays are synthetic fixtures and are not
experimental samples. See the upstream scikit-image data documentation for provenance.
