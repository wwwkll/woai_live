"""造一个带重复组件的 SKP 来测导入：同一个组件定义放 4 个实例，导入后应该有 4 份几何。"""
import skppy
from skppy.data_structure.model import Model
from skppy.data_structure.primitives import Transform

s = 39.37  # 1 米

model = Model()
definition = model.add_definition("柱")
d = definition.entities
v = [(0, 0, 0), (s, 0, 0), (s, 0, s), (0, 0, s), (0, s, 0), (s, s, 0), (s, s, s), (0, s, s)]
d.add_face([v[0], v[1], v[2], v[3]])
d.add_face([v[4], v[5], v[6], v[7]])
d.add_face([v[0], v[1], v[5], v[4]])
d.add_face([v[2], v[3], v[7], v[6]])
d.add_face([v[1], v[2], v[6], v[5]])
d.add_face([v[0], v[3], v[7], v[4]])

# 4 个实例，沿 X 排开 3 米
for i in range(4):
    model.entities.add_instance(definition, Transform.from_translation(i * 3 * s, 0, 0))

skppy.save(model, r"data\tmp\repeat.skp")
print("saved: definition with 6 faces, 4 instances")
