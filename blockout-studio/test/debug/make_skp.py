import skppy
from skppy.data_structure.model import Model

m = Model()
e = m.entities
s = 39.37  # 1 米
v = [(0,0,0),(s,0,0),(s,0,s),(0,0,s),(0,s,0),(s,s,0),(s,s,s),(0,s,s)]
e.add_face([v[0],v[1],v[2],v[3]])
e.add_face([v[4],v[5],v[6],v[7]])
e.add_face([v[0],v[1],v[5],v[4]])
e.add_face([v[2],v[3],v[7],v[6]])
e.add_face([v[1],v[2],v[6],v[5]])
e.add_face([v[0],v[3],v[7],v[4]])
skppy.save(m, r"data\tmp\cube.skp")
print("saved", len(e.faces), "faces")
